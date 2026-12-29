#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TTS 翻译双后端模块

支持两种翻译/TTS后端，通过配置 tts_translate.backend 切换：
- online（默认）：翻译走免费在线接口（MyMemory 优先，Google gtx 兜底），
  TTS 走 edge-tts（微软在线音色，mp3 输出）
- grpc：lopatnov/translate 自托管服务（https://github.com/lopatnov/translate），
  TranslateText 翻译 + SynthesizeSpeech 合成（Piper 音色，wav 输出），完全离线

所有函数均为阻塞调用，必须在后台线程中使用，严禁在主线程直接调用。
"""

import os
import re
import time
import uuid
import random
import asyncio
import tempfile
import threading

import requests

from logger_manager import get_logger

logger = get_logger("ADBTools.TtsTranslateBackend")

# 内部统一语言码：'zh' / 'en' / 'auto'（auto 仅可作为源语言）
# 在线接口语言码映射（MyMemory / Google 均使用 BCP47 风格）
_ONLINE_LANG_MAP = {'zh': 'zh-CN', 'en': 'en', 'auto': 'auto'}
# gRPC 服务语言码映射（bcp47 格式）
_GRPC_LANG_MAP = {'zh': 'zh', 'en': 'en', 'auto': ''}

# edge-tts 在线音色（按目标语言分组）
ONLINE_VOICES = {
    'zh': [
        'zh-CN-XiaoxiaoNeural',
        'zh-CN-YunxiNeural',
        'zh-CN-YunyangNeural',
        'zh-CN-XiaoyiNeural',
    ],
    'en': [
        'en-US-AriaNeural',
        'en-US-GuyNeural',
        'en-US-JennyNeural',
        'en-GB-SoniaNeural',
    ],
}

# 请求超时（秒）
_HTTP_TIMEOUT = 10
_GRPC_TIMEOUT = 60
# 在线接口单次查询长度上限（MyMemory 限制 500 字符，超长文本需切分后逐段翻译）
_ONLINE_MAX_QUERY = 500

# ==================== 在线接口限流防护 ====================
# 【修改此处】同一接口两次请求的最小间隔（秒），防止突发调用触发 429
_MIN_REQUEST_INTERVAL = 1.0
# 【修改此处】429/5xx 重试次数、退避上限（秒）与重试耗尽后的冷却时长（秒）
_MAX_RETRIES = 3
_RETRY_BACKOFF_CAP = 10.0
_COOLDOWN_SECONDS = 60
_RETRY_STATUS = {429, 500, 502, 503, 504}

_HTTP_LOCK = threading.Lock()
_LAST_REQUEST_TS = {}    # provider -> 上次请求时间
_PROVIDER_COOLDOWN = {}  # provider -> 冷却截止时间戳
_TRANSLATE_CACHE = {}   # (text, src, tgt) -> 译文，避免重复请求相同文本
_CACHE_MAX = 200


def _http_get_json(provider, url, params):
    """带节流/退避重试/冷却的 GET JSON 请求

    429/5xx 按 Retry-After 或指数退避重试；重试耗尽将该接口置入冷却，
    冷却期内调用直接抛错以便上层快速切换备用接口。
    """
    deadline = _PROVIDER_COOLDOWN.get(provider, 0)
    if time.time() < deadline:
        raise RuntimeError(
            f"限流冷却中（剩余 {int(deadline - time.time())} 秒）")

    # 节流：同一接口请求间隔不小于 _MIN_REQUEST_INTERVAL
    with _HTTP_LOCK:
        wait = _MIN_REQUEST_INTERVAL - (time.time() - _LAST_REQUEST_TS.get(provider, 0))
        if wait > 0:
            time.sleep(wait)
        _LAST_REQUEST_TS[provider] = time.time()

    last_err = None
    for attempt in range(_MAX_RETRIES):
        try:
            resp = requests.get(url, params=params, timeout=_HTTP_TIMEOUT)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            # 网络不可达/超时同样置入冷却，避免后续每次翻译都重复等待超时
            _PROVIDER_COOLDOWN[provider] = time.time() + _COOLDOWN_SECONDS
            raise RuntimeError(
                f"连接失败或超时（{e.__class__.__name__}），接口暂不可达，冷却 {_COOLDOWN_SECONDS} 秒") from e
        if resp.status_code in _RETRY_STATUS:
            retry_after = resp.headers.get('Retry-After', '')
            delay = float(retry_after) if retry_after.isdigit() else (2 ** attempt) + random.uniform(0, 0.5)
            delay = min(delay, _RETRY_BACKOFF_CAP)
            last_err = f"{resp.status_code} {resp.reason}"
            logger.warning(f"{provider} 返回 {resp.status_code}，{delay:.1f}s 后重试"
                           f"（{attempt + 1}/{_MAX_RETRIES}）")
            time.sleep(delay)
            continue
        resp.raise_for_status()
        return resp.json()

    _PROVIDER_COOLDOWN[provider] = time.time() + _COOLDOWN_SECONDS
    raise RuntimeError(
        f"{last_err}（重试 {_MAX_RETRIES} 次仍限流，冷却 {_COOLDOWN_SECONDS} 秒）")


def _split_text_chunks(text, max_len=_ONLINE_MAX_QUERY):
    """将超长文本按句子边界切分为不超过 max_len 的片段

    优先在句末标点处切分，超长单句再按逗号/空格细分，仍超长则硬切，
    最后贪心合并相邻短片段，减少请求次数。
    """
    text = text.strip()
    if len(text) <= max_len:
        return [text]
    parts = []
    for sentence in re.split(r'(?<=[.!?。！？])\s+', text):
        if len(sentence) <= max_len:
            parts.append(sentence)
            continue
        for sub in re.split(r'(?<=[,;，；])\s+|\s+', sentence):
            while len(sub) > max_len:
                parts.append(sub[:max_len])
                sub = sub[max_len:]
            if sub:
                parts.append(sub)
    chunks, buf = [], ''
    for part in parts:
        candidate = f"{buf} {part}" if buf else part
        if len(candidate) <= max_len:
            buf = candidate
        else:
            chunks.append(buf)
            buf = part
    if buf:
        chunks.append(buf)
    return chunks


def _cache_put(key, value):
    """写入译文缓存（超出上限时淘汰最早条目）"""
    if len(_TRANSLATE_CACHE) >= _CACHE_MAX:
        _TRANSLATE_CACHE.pop(next(iter(_TRANSLATE_CACHE)))
    _TRANSLATE_CACHE[key] = value


def get_backend_config():
    """读取后端相关配置"""
    from config_manager import config_manager
    return {
        'backend': config_manager.get('tts_translate.backend', 'online') or 'online',
        'grpc_address': config_manager.get('tts_translate.grpc_address', 'localhost:5100') or 'localhost:5100',
    }


# ==================== 翻译 ====================

def translate_text(text, source_lang, target_lang):
    """翻译文本，返回 (译文, 后端描述)

    Args:
        text: 待翻译文本
        source_lang: 源语言 'zh'/'en'/'auto'
        target_lang: 目标语言 'zh'/'en'
    """
    if not text or not text.strip():
        raise ValueError("待翻译文本不能为空")

    # 译文缓存：监听场景下相同文本不重复请求接口
    cache_key = (text.strip(), source_lang, target_lang)
    if cache_key in _TRANSLATE_CACHE:
        return _TRANSLATE_CACHE[cache_key], "译文缓存"

    cfg = get_backend_config()
    if cfg['backend'] == 'grpc':
        translated = _grpc_translate(text, source_lang, target_lang, cfg['grpc_address'])
        _cache_put(cache_key, translated)
        return translated, f"lopatnov/translate ({cfg['grpc_address']})"

    # 在线后端：auto 源语言先做启发式检测（含中文→zh，否则→en），
    # 再按 MyMemory 优先、Google 兜底的顺序尝试（部分网络环境 Google 不可达）
    if source_lang == 'auto':
        source_lang = 'zh' if re.search(r'[\u4e00-\u9fff]', text) else 'en'
        logger.info(f"自动检测源语言（启发式）: {source_lang}")
        if source_lang == target_lang:
            return text.strip(), "自动检测（源语言与目标语言相同，无需翻译）"
    # 超长文本切分后逐段翻译（MyMemory 单次查询上限 500 字符）
    chunks = _split_text_chunks(text)
    if len(chunks) > 1:
        logger.info(f"文本长度 {len(text)} 超过接口上限，切分为 {len(chunks)} 段逐段翻译")
    joiner = '' if target_lang == 'zh' else ' '
    errors = []
    for provider in (_translate_mymemory, _translate_google):
        try:
            parts = []
            for chunk in chunks:
                part = provider(chunk, source_lang, target_lang)
                if not part or not part.strip():
                    raise RuntimeError("返回空译文")
                parts.append(part.strip())
            translated = joiner.join(parts)
            _cache_put(cache_key, translated)
            return translated, provider.provider_name
        except Exception as e:
            errors.append(f"{provider.provider_name}: {e}")
            logger.warning(f"在线翻译失败: {errors[-1]}")
    hint = ""
    if any('429' in e or '冷却' in e or '额度' in e for e in errors):
        hint = "\n提示: 免费接口限流/额度不足，可稍后重试、配置 tts_translate.mymemory_email 提升额度，或切换 gRPC 后端"
    raise RuntimeError("在线翻译失败（已尝试所有接口）:\n" + "\n".join(errors) + hint)


def _translate_mymemory(text, source_lang, target_lang):
    """MyMemory 免费翻译接口（无需密钥，匿名有每日额度限制）"""
    from config_manager import config_manager
    langpair = f"{_ONLINE_LANG_MAP[source_lang]}|{_ONLINE_LANG_MAP[target_lang]}"
    params = {'q': text, 'langpair': langpair}
    # 可选配置邮箱可提升 MyMemory 免费额度（匿名额度较低易触发 429）
    email = config_manager.get('tts_translate.mymemory_email', '')
    if email:
        params['de'] = email
    data = _http_get_json(
        _translate_mymemory.provider_name,
        "https://api.mymemory.translated.net/get",
        params,
    )
    status = data.get('responseStatus')
    if status != 200:
        raise RuntimeError(f"接口返回错误: {data.get('responseDetails') or status}")
    translated = (data.get('responseData') or {}).get('translatedText', '')
    if 'MYMEMORY WARNING' in translated.upper():
        raise RuntimeError("MyMemory 免费额度已用完，请稍后重试、配置邮箱或切换gRPC后端")
    return translated


_translate_mymemory.provider_name = "MyMemory在线翻译"


def _translate_google(text, source_lang, target_lang):
    """Google gtx 免费翻译接口（无需密钥，部分网络环境可能不可达）"""
    data = _http_get_json(
        _translate_google.provider_name,
        "https://translate.googleapis.com/translate_a/single",
        {
            'client': 'gtx',
            'sl': _ONLINE_LANG_MAP[source_lang],
            'tl': _ONLINE_LANG_MAP[target_lang],
            'dt': 't',
            'q': text,
        },
    )
    # 返回结构: [[["译文片段","原文片段",...],...],...]
    segments = data[0] if data else []
    return "".join(seg[0] for seg in segments if seg and seg[0])


_translate_google.provider_name = "Google在线翻译"


def _grpc_translate(text, source_lang, target_lang, address):
    """lopatnov/translate gRPC TranslateText"""
    pb2, pb2_grpc = _import_grpc_stubs()
    import grpc
    try:
        with grpc.insecure_channel(address) as channel:
            stub = pb2_grpc.TranslateServiceStub(channel)
            request = pb2.TranslateTextRequest(
                text=text,
                source_language=_GRPC_LANG_MAP.get(source_lang, source_lang),
                target_language=_GRPC_LANG_MAP.get(target_lang, target_lang),
            )
            response = stub.TranslateText(request, timeout=_GRPC_TIMEOUT)
            return response.translated_text
    except grpc.RpcError as e:
        raise RuntimeError(_format_grpc_error(e)) from e


# ==================== TTS 合成 ====================

_LAST_OUTPUT_PATH = None  # 上一次合成的音频路径（供清理）


def _fresh_output_path(out_dir, ext):
    """生成唯一音频文件名并清理上一份

    固定文件名会导致 QMediaPlayer 同 URL 缓存不重载、播放旧音频，
    故每次合成使用唯一文件名；旧文件在播放器停止释放句柄后删除。
    """
    global _LAST_OUTPUT_PATH
    out_path = os.path.join(out_dir, f'tts_output_{uuid.uuid4().hex[:8]}.{ext}')
    if _LAST_OUTPUT_PATH and _LAST_OUTPUT_PATH != out_path:
        try:
            os.remove(_LAST_OUTPUT_PATH)
        except OSError:
            pass  # 旧文件仍被占用时跳过清理，不影响本次播放
    _LAST_OUTPUT_PATH = out_path
    return out_path

def synthesize_to_file(text, lang, voice, out_dir=None):
    """合成语音并保存到本地文件，返回音频文件路径

    Args:
        text: 待播报文本
        lang: 语言 'zh'/'en'
        voice: 音色名（online 为 edge-tts 音色；grpc 为 Piper 音色，空串用服务端默认）
        out_dir: 输出目录，默认使用系统临时目录下的 adbtools_tts
    """
    if not text or not text.strip():
        raise ValueError("待合成文本不能为空")

    if out_dir is None:
        out_dir = os.path.join(tempfile.gettempdir(), 'adbtools_tts')
    os.makedirs(out_dir, exist_ok=True)

    cfg = get_backend_config()
    if cfg['backend'] == 'grpc':
        audio_data = _grpc_synthesize(text, lang, voice, cfg['grpc_address'])
        out_path = _fresh_output_path(out_dir, 'wav')
        with open(out_path, 'wb') as f:
            f.write(audio_data)
        return out_path

    # 在线后端：edge-tts 输出 mp3
    if not voice:
        voice = ONLINE_VOICES.get(lang, ONLINE_VOICES['en'])[0]
    out_path = _fresh_output_path(out_dir, 'mp3')
    asyncio.run(_edge_synthesize(text, voice, out_path))
    if not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
        raise RuntimeError("edge-tts 合成失败：未生成有效音频文件")
    return out_path


async def _edge_synthesize(text, voice, out_path):
    """edge-tts 异步合成（在后台线程内通过 asyncio.run 驱动）"""
    import edge_tts
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(out_path)


def _format_grpc_error(e):
    """将 gRPC 状态错误转为可读提示（保留服务端 details 并附处理建议）"""
    code = e.code() if hasattr(e, 'code') else None
    details = (e.details() if hasattr(e, 'details') else '') or str(e)
    code_name = code.name if code is not None else 'UNKNOWN'
    hints = {
        'FAILED_PRECONDITION': '服务端模型或前置条件不满足（如 Piper 语音模型文件缺失），'
                               '请检查服务端 appsettings.json 中的模型路径并补齐模型文件，或切换回在线后端',
        'UNAVAILABLE': '无法连接 gRPC 服务，请检查服务是否已启动、地址端口是否正确',
        'DEADLINE_EXCEEDED': 'gRPC 调用超时，请检查服务端负载或模型是否首次加载耗时过长',
        'UNKNOWN': '服务端处理时抛异常（常见为翻译/检测模型文件缺失或损坏），'
                   '请检查服务端 models 目录是否补齐 encoder/decoder onnx 等模型文件，或查看服务端控制台日志',
    }
    hint = hints.get(code_name, '')
    msg = f"gRPC 调用失败 [{code_name}]: {details}"
    return f"{msg}\n{hint}" if hint else msg


def _grpc_synthesize(text, lang, voice, address):
    """lopatnov/translate gRPC SynthesizeSpeech，返回 wav 字节"""
    pb2, pb2_grpc = _import_grpc_stubs()
    import grpc
    try:
        with grpc.insecure_channel(address) as channel:
            stub = pb2_grpc.TranslateServiceStub(channel)
            request = pb2.SynthesizeSpeechRequest(
                text=text,
                language=_GRPC_LANG_MAP.get(lang, lang),
                voice=voice or '',
                speed=1.0,
            )
            response = stub.SynthesizeSpeech(request, timeout=_GRPC_TIMEOUT)
            if not response.audio_data:
                raise RuntimeError("gRPC 服务返回空音频，请检查服务端 TTS 模型是否已配置")
            return response.audio_data
    except grpc.RpcError as e:
        raise RuntimeError(_format_grpc_error(e)) from e


def grpc_list_voices(address):
    """查询 lopatnov/translate 服务可用音色列表（GetCapabilities）"""
    pb2, pb2_grpc = _import_grpc_stubs()
    import grpc
    try:
        with grpc.insecure_channel(address) as channel:
            stub = pb2_grpc.TranslateServiceStub(channel)
            response = stub.GetCapabilities(pb2.GetCapabilitiesRequest(), timeout=_HTTP_TIMEOUT)
            if not response.tts_available:
                raise RuntimeError("gRPC 服务未启用 TTS（tts_available=False），请检查服务端 Piper 模型配置")
            return list(response.available_voices)
    except grpc.RpcError as e:
        raise RuntimeError(_format_grpc_error(e)) from e


def _import_grpc_stubs():
    """延迟导入 gRPC 依赖与 stub，未安装 grpcio 时给出明确提示"""
    try:
        import grpc  # noqa: F401
        from Function_Moudle.tts_translate_grpc import translate_pb2, translate_pb2_grpc
        return translate_pb2, translate_pb2_grpc
    except ImportError as e:
        raise RuntimeError(
            f"gRPC 后端依赖缺失（{e}），请先安装: pip install grpcio；"
            f"或在后端设置中切换回在线服务"
        )
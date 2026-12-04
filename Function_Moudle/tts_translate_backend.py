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
import asyncio
import tempfile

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

    cfg = get_backend_config()
    if cfg['backend'] == 'grpc':
        translated = _grpc_translate(text, source_lang, target_lang, cfg['grpc_address'])
        return translated, f"lopatnov/translate ({cfg['grpc_address']})"

    # 在线后端：auto 源语言先做启发式检测（含中文→zh，否则→en），
    # 再按 MyMemory 优先、Google 兜底的顺序尝试（部分网络环境 Google 不可达）
    if source_lang == 'auto':
        source_lang = 'zh' if re.search(r'[\u4e00-\u9fff]', text) else 'en'
        logger.info(f"自动检测源语言（启发式）: {source_lang}")
        if source_lang == target_lang:
            return text.strip(), "自动检测（源语言与目标语言相同，无需翻译）"
    errors = []
    for provider in (_translate_mymemory, _translate_google):
        try:
            translated = provider(text, source_lang, target_lang)
            if translated and translated.strip():
                return translated.strip(), provider.provider_name
            errors.append(f"{provider.provider_name}: 返回空译文")
        except Exception as e:
            errors.append(f"{provider.provider_name}: {e}")
            logger.warning(f"在线翻译失败: {errors[-1]}")
    raise RuntimeError("在线翻译失败（已尝试所有接口）:\n" + "\n".join(errors))


def _translate_mymemory(text, source_lang, target_lang):
    """MyMemory 免费翻译接口（无需密钥，匿名有每日额度限制）"""
    langpair = f"{_ONLINE_LANG_MAP[source_lang]}|{_ONLINE_LANG_MAP[target_lang]}"
    resp = requests.get(
        "https://api.mymemory.translated.net/get",
        params={'q': text, 'langpair': langpair},
        timeout=_HTTP_TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()
    status = data.get('responseStatus')
    if status != 200:
        raise RuntimeError(f"接口返回错误: {data.get('responseDetails') or status}")
    return (data.get('responseData') or {}).get('translatedText', '')


_translate_mymemory.provider_name = "MyMemory在线翻译"


def _translate_google(text, source_lang, target_lang):
    """Google gtx 免费翻译接口（无需密钥，部分网络环境可能不可达）"""
    resp = requests.get(
        "https://translate.googleapis.com/translate_a/single",
        params={
            'client': 'gtx',
            'sl': _ONLINE_LANG_MAP[source_lang],
            'tl': _ONLINE_LANG_MAP[target_lang],
            'dt': 't',
            'q': text,
        },
        timeout=_HTTP_TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()
    # 返回结构: [[["译文片段","原文片段",...],...],...]
    segments = data[0] if data else []
    return "".join(seg[0] for seg in segments if seg and seg[0])


_translate_google.provider_name = "Google在线翻译"


def _grpc_translate(text, source_lang, target_lang, address):
    """lopatnov/translate gRPC TranslateText"""
    pb2, pb2_grpc = _import_grpc_stubs()
    import grpc
    with grpc.insecure_channel(address) as channel:
        stub = pb2_grpc.TranslateServiceStub(channel)
        request = pb2.TranslateTextRequest(
            text=text,
            source_language=_GRPC_LANG_MAP.get(source_lang, source_lang),
            target_language=_GRPC_LANG_MAP.get(target_lang, target_lang),
        )
        response = stub.TranslateText(request, timeout=_GRPC_TIMEOUT)
        return response.translated_text


# ==================== TTS 合成 ====================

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
        out_path = os.path.join(out_dir, 'tts_grpc_output.wav')
        with open(out_path, 'wb') as f:
            f.write(audio_data)
        return out_path

    # 在线后端：edge-tts 输出 mp3
    if not voice:
        voice = ONLINE_VOICES.get(lang, ONLINE_VOICES['en'])[0]
    out_path = os.path.join(out_dir, 'tts_edge_output.mp3')
    asyncio.run(_edge_synthesize(text, voice, out_path))
    if not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
        raise RuntimeError("edge-tts 合成失败：未生成有效音频文件")
    return out_path


async def _edge_synthesize(text, voice, out_path):
    """edge-tts 异步合成（在后台线程内通过 asyncio.run 驱动）"""
    import edge_tts
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(out_path)


def _grpc_synthesize(text, lang, voice, address):
    """lopatnov/translate gRPC SynthesizeSpeech，返回 wav 字节"""
    pb2, pb2_grpc = _import_grpc_stubs()
    import grpc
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


def grpc_list_voices(address):
    """查询 lopatnov/translate 服务可用音色列表（GetCapabilities）"""
    pb2, pb2_grpc = _import_grpc_stubs()
    import grpc
    with grpc.insecure_channel(address) as channel:
        stub = pb2_grpc.TranslateServiceStub(channel)
        response = stub.GetCapabilities(pb2.GetCapabilitiesRequest(), timeout=_HTTP_TIMEOUT)
        if not response.tts_available:
            raise RuntimeError("gRPC 服务未启用 TTS（tts_available=False），请检查服务端 Piper 模型配置")
        return list(response.available_voices)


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
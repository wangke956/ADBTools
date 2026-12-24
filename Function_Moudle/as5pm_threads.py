#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AS5PM项目专用功能线程 - 支持 ADB 和 U2 两种连接模式

包含：
- XingtuDebugThread: 星图开Debug模式（touch debug.switch + sync + reboot）
- UnlockGpsThread: 解GPS锁（root + remount + setenforce 0 + chmod）
- GoogleVoiceEngineeringThread: 进入谷歌语音工程模式
- AS5PMFullLogPullThread: 一键拉取全量日志（/mnt/vendor/logdata/sovp/logserver_debug）
"""

import os
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid
from datetime import datetime

from PyQt6.QtCore import pyqtSignal, QThread

from Function_Moudle.base_thread import BaseThread
from logger_manager import get_logger

try:
    from adb_utils import adb_utils
except ImportError:
    from fallbacks import ADBUtilsFallback
    adb_utils = ADBUtilsFallback()

logger = get_logger("ADBTools.AS5PMThreads")


class AS5PMBaseThread(BaseThread):
    """AS5PM功能线程基类，封装双模式命令执行"""

    result_signal = pyqtSignal(str)  # 最终结果输出

    def __init__(self, device_id, connection_mode='adb', u2_device=None, thread_name=None):
        super().__init__(thread_name)
        self.device_id = device_id
        # connection_mode 可能为 None，统一回退到 'adb'
        self.connection_mode = connection_mode or 'adb'
        self.u2_device = u2_device
        # 静默模式：不向UI回显每条命令，仅保留进度/关键报错/结果（默认关闭）
        self.quiet_commands = False

    def _check_device(self):
        """校验设备连接，返回是否可执行"""
        if self.connection_mode == 'u2':
            if not self.u2_device:
                self.result_signal.emit("U2设备连接无效，无法执行AS5PM功能")
                return False
        elif not self.device_id:
            self.result_signal.emit("设备ID无效，无法执行AS5PM功能")
            return False
        return True

    @staticmethod
    def _normalize_output(result):
        """统一提取命令输出文本（兼容 subprocess 结果 / u2 ShellResponse / 字符串）"""
        if result is None:
            return ""
        if hasattr(result, 'output'):
            return str(result.output or "").strip()
        if hasattr(result, 'stdout'):
            return str(result.stdout or "").strip()
        return str(result).strip()

    def _run_shell(self, shell_cmd, timeout=30):
        """执行设备端shell命令（不含 adb -s xxx shell 前缀），按连接模式分发

        Returns:
            (ok, output): ok为是否执行成功，output为输出文本
        """
        try:
            if self.connection_mode == 'u2' and self.u2_device:
                if not self.quiet_commands:
                    self.progress_signal.emit(f"[U2 shell] {shell_cmd}")
                res = self.u2_device.shell(shell_cmd, timeout=timeout)
                output = self._normalize_output(res)
                exit_code = getattr(res, 'exit_code', 0)
                return exit_code == 0, output
            else:
                if not self.quiet_commands:
                    self.progress_signal.emit(f"adb -s {self.device_id} shell {shell_cmd}")
                res = adb_utils.run_adb_command(
                    f"shell {shell_cmd}", self.device_id, timeout=timeout)
                output = self._normalize_output(res)
                ok = getattr(res, 'returncode', 1) == 0
                if not ok:
                    err = str(getattr(res, 'stderr', '') or '').strip()
                    output = f"{output}\n{err}".strip() if err else output
                return ok, output
        except Exception as e:
            return False, f"命令执行异常: {e}"

    def _run_adb(self, adb_cmd, timeout=30):
        """执行ADB级命令（root/remount/reboot/pull等），两种模式均走adb进程

        Returns:
            (ok, output)
        """
        try:
            if not self.quiet_commands:
                self.progress_signal.emit(f"adb -s {self.device_id} {adb_cmd}")
            res = adb_utils.run_adb_command(adb_cmd, self.device_id, timeout=timeout)
            output = self._normalize_output(res)
            ok = getattr(res, 'returncode', 1) == 0
            if not ok:
                err = str(getattr(res, 'stderr', '') or '').strip()
                output = f"{output}\n{err}".strip() if err else output
            return ok, output
        except Exception as e:
            return False, f"命令执行异常: {e}"


class XingtuDebugThread(AS5PMBaseThread):
    """星图开Debug模式线程

    命令序列：
        cd /Map/ttndata/files/maps
        touch debug.switch
        ls -al
        sync
        reboot（执行前由管理器弹窗确认）
    """

    MAPS_DIR = "/Map/ttndata/files/maps"

    def __init__(self, device_id, connection_mode='adb', u2_device=None):
        super().__init__(device_id, connection_mode, u2_device, "XingtuDebugThread")

    def build_shell_command(self):
        """构造创建debug开关并落盘的shell命令"""
        return (
            f"cd {self.MAPS_DIR} && touch debug.switch && ls -al && sync"
        )

    def _run_implementation(self):
        if not self._check_device():
            return

        self.progress_signal.emit("开始执行星图开Debug模式...")
        ok, output = self._run_shell(self.build_shell_command(), timeout=30)
        if output:
            self.progress_signal.emit(f"命令返回:\n{output}")
        if not ok:
            self.result_signal.emit("星图开Debug模式失败：创建debug.switch未成功，已取消重启")
            return

        self.progress_signal.emit("debug.switch已创建并sync落盘，正在重启设备...")
        ok, output = self._run_adb("reboot", timeout=30)
        if ok:
            self.result_signal.emit("星图开Debug模式执行成功！设备正在重启，重启后Debug模式生效")
        else:
            self.result_signal.emit(f"debug.switch已创建，但重启设备失败: {output or '未知错误'}")


class UnlockGpsThread(AS5PMBaseThread):
    """解GPS锁线程

    命令序列：
        adb root
        adb remount
        adb shell setenforce 0
        adb shell getenforce
        adb shell chmod -R 777 /Map/ttndata
    注：原始需求中的 chmod -r 为笔误，chmod 递归选项应为大写 -R
    """

    GPS_DATA_DIR = "/Map/ttndata"

    def __init__(self, device_id, connection_mode='adb', u2_device=None):
        super().__init__(device_id, connection_mode, u2_device, "UnlockGpsThread")

    def _run_implementation(self):
        if not self._check_device():
            return

        self.progress_signal.emit("开始执行解GPS锁...")

        # 1. adb root（root/remount为ADB级命令，U2模式下同样走adb进程）
        ok, output = self._run_adb("root", timeout=30)
        self.progress_signal.emit(f"adb root 结果: {output or '(空)'}")
        if not ok and "already running as root" not in output.lower():
            self.result_signal.emit(f"解GPS锁失败：adb root 执行失败: {output or '未知错误'}")
            return
        # adbd以root重启需要短暂等待，避免后续命令连接失败
        time.sleep(2)

        # 2. adb remount
        ok, output = self._run_adb("remount", timeout=30)
        self.progress_signal.emit(f"adb remount 结果: {output or '(空)'}")
        if not ok:
            self.progress_signal.emit("警告：remount未成功，继续尝试后续步骤")

        # 3. setenforce 0
        ok, output = self._run_shell("setenforce 0", timeout=15)
        if not ok:
            self.result_signal.emit(f"解GPS锁失败：setenforce 0 执行失败: {output or '未知错误'}")
            return

        # 4. getenforce 回显确认
        ok, output = self._run_shell("getenforce", timeout=15)
        self.progress_signal.emit(f"当前SELinux状态: {output or '(空)'}")
        if output and "permissive" not in output.lower():
            self.progress_signal.emit("警告：SELinux未处于Permissive状态，解GPS锁可能未生效")

        # 5. chmod -R 777 /Map/ttndata
        ok, output = self._run_shell(f"chmod -R 777 {self.GPS_DATA_DIR}", timeout=60)
        if ok:
            self.result_signal.emit("解GPS锁执行成功！已关闭SELinux强制模式并放开 /Map/ttndata 权限")
        else:
            self.result_signal.emit(f"解GPS锁失败：chmod 执行失败: {output or '未知错误'}")


class GoogleVoiceEngineeringThread(AS5PMBaseThread):
    """进入谷歌语音工程模式线程

    命令：
        am start com.saicmotor.voiceservice/com.saicmotor.voiceagent.VREngineModeActivity
    """

    COMPONENT = (
        "com.saicmotor.voiceservice/"
        "com.saicmotor.voiceagent.VREngineModeActivity"
    )

    def __init__(self, device_id, connection_mode='adb', u2_device=None):
        super().__init__(device_id, connection_mode, u2_device, "GoogleVoiceEngineeringThread")

    def build_shell_command(self):
        return f"am start {self.COMPONENT}"

    def _run_implementation(self):
        if not self._check_device():
            return

        self.progress_signal.emit("正在进入谷歌语音工程模式...")
        ok, output = self._run_shell(self.build_shell_command(), timeout=30)
        if output:
            self.progress_signal.emit(f"命令返回: {output}")
        if ok and "error" not in output.lower():
            self.result_signal.emit("进入谷歌语音工程模式成功！")
        else:
            self.result_signal.emit(f"进入谷歌语音工程模式失败: {output or '未知错误'}")


class _PullProgressMonitor(QThread):
    """拉取进度监视线程：每秒统计本地已落盘大小/文件数，变化时发出进度信号

    adb pull的百分比用\\r刷新且被命令封装一次性捕获，无法实时读取，
    故以本地落盘量对比设备端总量计算进度，pull与tar方式均适用。
    用QThread而非普通threading.Thread，保证跨线程信号经Qt队列正常投递到主界面。
    """

    progress_signal = pyqtSignal(str)

    def __init__(self, local_dir, total_bytes, total_files, stop_event):
        super().__init__()
        self.local_dir = local_dir
        self.total_bytes = total_bytes
        self.total_files = total_files
        self.stop_event = stop_event

    @staticmethod
    def _fmt_size(num_bytes):
        """字节数转可读文本"""
        if num_bytes >= 1024 * 1024:
            return f"{num_bytes / 1024 / 1024:.1f}MB"
        return f"{num_bytes / 1024:.1f}KB"

    def run(self):
        last_key = None
        while not self.stop_event.is_set():
            local_bytes, local_files = 0, 0
            for root, _, files in os.walk(self.local_dir):
                for name in files:
                    try:
                        size = os.path.getsize(os.path.join(root, name))
                    except OSError:
                        # 文件可能正在写入/被滚动删除，跳过即可
                        continue
                    local_bytes += size
                    # tar兜底方式的临时tar包计入字节进度但不计文件数，避免显示1/N的误导
                    if not name.endswith(".tar"):
                        local_files += 1
            if self.total_bytes > 0:
                # 未完成前封顶99%，避免tar头开销/块舍入导致提前显示100%
                percent = min(99, int(local_bytes * 100 / self.total_bytes))
                text = (f"拉取进度: {percent}% "
                        f"({local_files}/{self.total_files}个文件, "
                        f"{self._fmt_size(local_bytes)}/{self._fmt_size(self.total_bytes)})")
            else:
                text = (f"拉取中: 已拉取{local_files}个文件, "
                        f"{self._fmt_size(local_bytes)}")
            key = (local_bytes, local_files)
            if key != last_key:
                self.progress_signal.emit(text)
                last_key = key
            self.stop_event.wait(1.0)


class AS5PMFullLogPullThread(AS5PMBaseThread):
    """AS5PM一键拉取全量日志线程

    将设备 /mnt/vendor/logdata/sovp/logserver_debug 目录整体拉取到本地保存路径，
    以时间戳子目录存放，避免覆盖历史日志。pull为ADB级命令，两种模式均走adb进程。
    日志文件为root私有（0600），需先获取Root权限；拉取后校验设备端/本地文件清单，
    缺失文件（如打包瞬间正在滚动写入的日志）逐个补拉。
    """

    REMOTE_LOG_DIR = "/mnt/vendor/logdata/sovp/logserver_debug"

    def __init__(self, device_id, save_path, connection_mode='adb', u2_device=None):
        super().__init__(device_id, connection_mode, u2_device, "AS5PMFullLogPullThread")
        self.save_path = save_path
        # 拉取过程命令繁多（尤其补拉阶段），UI只保留进度/关键报错/结果
        self.quiet_commands = True

    def _run_implementation(self):
        if not self._check_device():
            return
        if not self.save_path:
            self.result_signal.emit("日志保存路径不能为空")
            return

        # 创建本地时间戳子目录
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        local_dir = os.path.join(self.save_path, f"logserver_debug_{timestamp}")
        try:
            os.makedirs(local_dir, exist_ok=True)
        except OSError as e:
            self.result_signal.emit(f"创建本地保存目录失败: {e}")
            return

        # 先确认设备端目录可访问：日志为root私有(0600)，非root会Permission denied，
        # 此时adb pull只能建目录读不到内容，需先获取Root权限
        ok, output = self._run_shell(f"ls -d {self.REMOTE_LOG_DIR}", timeout=15)
        if not ok and "permission denied" in output.lower():
            self.progress_signal.emit("日志目录需Root权限访问，正在尝试 adb root...")
            self._run_adb("root", timeout=30)
            # adbd以root重启需要短暂等待，避免后续命令连接失败
            time.sleep(3)
            ok, output = self._run_shell(f"ls -d {self.REMOTE_LOG_DIR}", timeout=15)
        if not ok:
            self.result_signal.emit(
                f"无法访问全量日志目录 {self.REMOTE_LOG_DIR}: {output}\n"
                f"请确认设备为AS5PM项目且已产生日志；如提示Permission denied，"
                f"请先在ADB页获取Root权限后重试")
            return

        self.progress_signal.emit(
            f"开始拉取全量日志: {self.REMOTE_LOG_DIR} -> {local_dir}")
        # 拉取前统计设备端总量，用于实时进度百分比显示
        total_bytes, total_files = self._get_remote_totals()
        if total_bytes > 0:
            self.progress_signal.emit(
                f"设备端日志总量: {self._fmt_size(total_bytes)}，共{total_files}个文件")
        stop_event = threading.Event()
        monitor = _PullProgressMonitor(local_dir, total_bytes, total_files, stop_event)
        monitor.progress_signal.connect(self.progress_signal)
        monitor.start()
        try:
            # 全量日志可能较大，超时放宽到10分钟；中文路径经英文中转目录规避adb路径bug
            ok, output = self._pull_to_local(self.REMOTE_LOG_DIR, local_dir, timeout=600)
        finally:
            stop_event.set()
            monitor.wait(3000)
        if output:
            # 只保留首行关键信息，避免adb多行输出刷屏
            label = "pull完成" if ok else "pull报错"
            self.progress_signal.emit(f"{label}: {output.splitlines()[0]}")
        if ok:
            self.result_signal.emit(
                f"全量日志拉取完成！{self._verify_completeness(local_dir)}\n已保存到: {local_dir}")
            return

        # pull失败时统计本地实际拉到的文件数：无文件（如非root只能建空目录）则
        # 自动改用设备端tar打包+exec-out回传方式重拉；部分成功则提示并校验补拉。
        pulled_count = sum(len(files) for _, _, files in os.walk(local_dir))
        if pulled_count == 0:
            self.progress_signal.emit(
                "adb pull未拉取到任何文件，改用tar打包方式重新拉取...")
            stop_event = threading.Event()
            monitor = _PullProgressMonitor(local_dir, total_bytes, total_files, stop_event)
            monitor.progress_signal.connect(self.progress_signal)
            monitor.start()
            try:
                tar_ok, tar_msg = self._pull_via_tar(local_dir, stop_event)
            finally:
                stop_event.set()
                monitor.wait(3000)
            if tar_ok:
                self.result_signal.emit(
                    f"全量日志拉取完成（tar方式）！{tar_msg}，"
                    f"{self._verify_completeness(local_dir)}\n已保存到: {local_dir}")
            else:
                self.result_signal.emit(
                    f"全量日志拉取失败: {tar_msg}\n原始pull错误: {output or '未知错误'}\n"
                    f"如提示权限不足，请先在ADB页获取Root权限后重试")
            return

        self.result_signal.emit(
            f"全量日志拉取基本完成（已拉取{pulled_count}个文件），个别文件失败: {output or '未知错误'}\n"
            f"{self._verify_completeness(local_dir)}\n已保存到: {local_dir}")

    def _get_remote_totals(self):
        """统计设备端日志总大小与文件数，用于进度百分比计算

        du/find统计命令部分toybox版本将结果输出到stderr，合并两路输出确保可解析；
        失败时返回(0,0)，进度监视退化为仅显示已拉取大小/文件数。
        """
        cmd = f"du -sk {self.REMOTE_LOG_DIR}; find {self.REMOTE_LOG_DIR} -type f | wc -l"
        if self.connection_mode == 'u2' and self.u2_device:
            ok, output = self._run_shell(cmd, timeout=30)
        else:
            if not self.quiet_commands:
                self.progress_signal.emit(f"adb -s {self.device_id} shell {cmd}")
            # 整条shell命令加双引号：避免Windows cmd.exe把命令内的 |/; 当本地管道/分隔符解释
            res = adb_utils.run_adb_command(
                f'shell "{cmd}"', self.device_id, timeout=30,
                capture_output=False, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT)
            output = self._normalize_output(res)
            ok = getattr(res, 'returncode', 1) == 0
        if not ok:
            return 0, 0
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        total_bytes, total_files = 0, 0
        try:
            if lines:
                total_bytes = int(lines[0].split()[0]) * 1024
            if len(lines) > 1:
                total_files = int(lines[-1].split()[0])
        except (ValueError, IndexError):
            pass
        return total_bytes, total_files

    @staticmethod
    def _fmt_size(num_bytes):
        """字节数转可读文本"""
        if num_bytes >= 1024 * 1024:
            return f"{num_bytes / 1024 / 1024:.1f}MB"
        return f"{num_bytes / 1024:.1f}KB"

    def _verify_completeness(self, local_dir):
        """校验拉取完整性：对比设备端与本地文件清单，缺失文件逐个补拉

        设备端tar打包瞬间正在滚动写入的日志可能被toybox tar跳过，
        通过find清单对比+单文件pull兜底，确保日志完整。返回结果说明文本。
        """
        ok, output = self._run_shell(f"find {self.REMOTE_LOG_DIR} -type f", timeout=30)
        if not ok:
            return f"完整性校验跳过（无法列出设备端文件清单）: {output}"
        prefix = self.REMOTE_LOG_DIR.rstrip("/") + "/"
        remote_files = {
            line.strip()[len(prefix):] for line in output.splitlines()
            if line.strip().startswith(prefix)
        }
        local_files = set()
        # pull目录与tar解包都会在local_dir下再嵌套一层logserver_debug/，
        # 存在该子目录时以其为对比基准；失败的pull可能残留其它顶层目录，
        # 不能要求顶层唯一，否则相对路径错位导致全量误判缺失
        walk_root = local_dir
        nested = os.path.join(local_dir, os.path.basename(self.REMOTE_LOG_DIR))
        if os.path.isdir(nested):
            walk_root = nested
        for root, _, files in os.walk(walk_root):
            for name in files:
                rel = os.path.relpath(os.path.join(root, name), walk_root)
                local_files.add(rel.replace(os.sep, "/"))
        missing = sorted(remote_files - local_files)
        if not missing:
            return f"完整性校验通过：设备端{len(remote_files)}个文件已全部拉取"
        # 缺失文件逐个补拉（典型为打包瞬间正在写入的活跃日志），不刷屏文件清单
        self.progress_signal.emit(f"发现{len(missing)}个文件缺失，正在逐个补拉...")
        recovered = 0
        for rel in missing:
            local_file = os.path.join(walk_root, rel.replace("/", os.sep))
            pull_ok, _ = self._pull_single_file(f"{prefix}{rel}", local_file)
            if pull_ok:
                recovered += 1
        still_missing = len(missing) - recovered
        if still_missing == 0:
            return f"完整性校验：补拉{recovered}个缺失文件后，设备端{len(remote_files)}个文件已全部拉取"
        return (f"完整性校验：已补拉{recovered}个，仍有{still_missing}个文件缺失"
                f"（可能正在写入或已滚动删除），可稍后重试")

    def _make_staging_dir(self, local_dir):
        """创建纯英文中转目录：adb收到的完整路径必须全ASCII（父路径含中文同样触发bug），
        故放在目标盘符根目录；根目录不可写时退回系统临时目录（可能跨盘，移动会拷贝）"""
        name = f".adb_pull_tmp_{uuid.uuid4().hex[:8]}"
        drive = os.path.splitdrive(os.path.abspath(local_dir))[0]
        candidates = [os.path.join(drive + os.sep, name),
                      os.path.join(tempfile.gettempdir(), name)]
        for cand in candidates:
            try:
                os.makedirs(cand, exist_ok=True)
                return cand
            except OSError:
                continue
        return None

    def _pull_to_local(self, remote_path, local_dir, timeout=600):
        """目录pull：先拉到纯英文中转目录，再移动到目标目录

        adb在Windows上处理含中文的目标路径存在bug：UTF-8字节长与字符数混淆
        导致目录名被截断/误建为文件，子文件创建报"Not a directory"（新旧版本均复现）。
        中转目录优先与目标同盘符，移动为同卷重命名，无额外拷贝开销。
        """
        if local_dir.isascii():
            return self._run_adb(f'pull {remote_path} "{local_dir}"', timeout=timeout)
        staging = self._make_staging_dir(local_dir)
        if staging is None:
            return False, "创建中转目录失败（盘符根目录与临时目录均不可写）"
        ok, output = self._run_adb(f'pull {remote_path} "{staging}"', timeout=timeout)
        if ok:
            try:
                for entry in os.listdir(staging):
                    shutil.move(os.path.join(staging, entry),
                                os.path.join(local_dir, entry))
            except (OSError, shutil.Error) as e:
                return False, f"拉取成功但移动到目标目录失败: {e}（文件保留在 {staging}）"
        shutil.rmtree(staging, ignore_errors=True)
        return ok, output

    def _pull_single_file(self, remote_file, local_file, timeout=60):
        """单文件pull（补拉用），中文目标路径同样经英文中转规避adb路径bug"""
        try:
            os.makedirs(os.path.dirname(local_file), exist_ok=True)
        except OSError as e:
            return False, str(e)
        if local_file.isascii():
            return self._run_adb(f'pull "{remote_file}" "{local_file}"', timeout=timeout)
        staging = self._make_staging_dir(local_file)
        if staging is None:
            return False, "创建中转目录失败"
        try:
            ok, output = self._run_adb(
                f'pull "{remote_file}" "{staging}"', timeout=timeout)
            if ok:
                pulled = os.path.join(staging, os.path.basename(remote_file))
                shutil.move(pulled, local_file)
            shutil.rmtree(staging, ignore_errors=True)
            return ok, output
        except (OSError, shutil.Error) as e:
            return False, f"补拉移动失败: {e}"

    def _pull_via_tar(self, local_dir, stop_event=None):
        """tar方式拉取：设备端 tar -ch 打包（-h兼容软链接），exec-out二进制流回传，本地解包

        adb pull失败时的兜底方式；打包瞬间正在写入的文件可能被跳过，
        由_verify_completeness对比清单补拉。stop_event用于回传完成后提前停止
        进度监视，避免解包阶段tar包与解包文件重复计入。返回 (ok, 说明文本)。
        """
        remote_parent = os.path.dirname(self.REMOTE_LOG_DIR)
        remote_name = os.path.basename(self.REMOTE_LOG_DIR)
        tar_path = os.path.join(local_dir, f"{remote_name}.tar")
        adb_path = adb_utils.get_adb_path()
        cmd = [
            adb_path, "-s", self.device_id, "exec-out",
            f"tar -ch -C {remote_parent} {remote_name}"
        ]
        self.progress_signal.emit("设备端tar打包回传中（进度按回传量实时显示）...")
        try:
            # exec-out为二进制通道，直接写文件避免文本转码损坏tar流；stderr单独收集用于报错
            with open(tar_path, "wb") as f:
                proc = subprocess.run(
                    cmd, stdout=f, stderr=subprocess.PIPE, timeout=600)
            if proc.returncode != 0:
                err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
                return False, f"设备端tar打包失败: {err or '未知错误'}"
            if not os.path.exists(tar_path) or os.path.getsize(tar_path) == 0:
                return False, "设备端tar输出为空，请确认设备支持tar命令"
            # 回传已完成，停止进度监视后再解包，避免tar包与解包文件重复计入
            if stop_event is not None:
                stop_event.set()
            self.progress_signal.emit("tar包回传完成，正在解包...")
            # 解包到本地目录（tar内已含logserver_debug顶层目录）
            with tarfile.open(tar_path, "r:") as tf:
                # 失败的pull可能把设备端目录写成了同名普通文件（ENOTDIR现场），
                # 先清理与tar目录成员冲突的本地文件，避免解包失败
                for member in tf.getmembers():
                    if member.isdir():
                        conflict = os.path.join(local_dir, member.name)
                        if os.path.isfile(conflict):
                            try:
                                os.remove(conflict)
                            except OSError:
                                pass
                try:
                    tf.extractall(local_dir, filter="data")
                except TypeError:
                    # 兼容不支持filter参数的旧版Python
                    tf.extractall(local_dir)
            os.remove(tar_path)
            # 删除tar包后再计数，避免把tar包本身计入解包文件数
            file_count = sum(len(files) for _, _, files in os.walk(local_dir))
            return True, f"共解包{file_count}个文件"
        except subprocess.TimeoutExpired:
            return False, "tar打包拉取超时（超过10分钟）"
        except tarfile.TarError as e:
            return False, f"tar解包失败（设备端可能不支持tar或输出被截断）: {e}"
        except Exception as e:
            return False, f"tar方式拉取异常: {e}"
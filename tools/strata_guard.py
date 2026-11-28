# -*- coding: utf-8 -*-
r"""strata_guard.py - 把显存自动让给 ComfyUI / 无界工作台。

为什么需要它：
  Strata 自己不感知别的程序要显卡。
    - idle_unload_s        只按"自己的请求闲置多久"计时，跟 ComfyUI 开没开没关系
    - min_free_vram_mib    只在"下次加载前"检查空闲显存，已经加载的内存它不会主动让
  所以工作台一开，8GB 卡上就是 Strata 占着 7.5GB、ComfyUI 直接 OOM。

这个守护进程补上这一段：
  1. 每 N 秒探测 ComfyUI 的 /system_stats（默认 127.0.0.1:8188）
  2. ComfyUI 起来了、且 Strata 模型是 loaded 状态 -> POST /v1/unload
     （实测 3.3 秒放掉 ~6GB 显存 + ~22GB 内存，服务不退出、端口还在）
  3. 正在跑请求时 unload 会返回 busy（不会打断），等它跑完再让
  4. --preload：ComfyUI 关掉一段时间后自动把模型装回来（约 95 秒，后台线程）

用法：
  python\pythonw.exe strata_guard.py                 # 常驻
  python\python.exe  strata_guard.py --once --dry-run  # 探测一次，只打印不动手
  python\python.exe  strata_guard.py --stop          # 停止常驻实例
"""

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(ROOT, "logs", "guard.log")
PID_PATH = os.path.join(ROOT, "logs", "guard.pid")
PAUSE_PATH = os.path.join(ROOT, "logs", "guard.pause")


def log(msg):
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    # pythonw 下 sys.stdout 是 None，直接 print 会崩，所以先判断
    try:
        if sys.stdout is not None:
            print(line, flush=True)
    except Exception:
        pass
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 3 * 1024 * 1024:
            os.replace(LOG_PATH, LOG_PATH + ".old")
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def call(url, method="GET", timeout=2.0):
    """-> (http_status, parsed_body). 401/404/500 也算拿到响应；连不上返回 (None, None)。"""
    data = b"{}" if method == "POST" else None
    req = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, body = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, body = e.code, e.read()
    except Exception:
        return None, None
    text = body.decode("utf-8", "replace")
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


def comfy_up(base, timeout=1.5):
    """ComfyUI 一启动 /system_stats 就可用，早于它加载任何模型 —— 这是最合适的触发点。"""
    status, _ = call(base.rstrip("/") + "/system_stats", timeout=timeout)
    return status == 200


def strata_loaded(base):
    status, body = call(base.rstrip("/") + "/health", timeout=2.0)
    if status != 200 or not isinstance(body, dict):
        return None
    return bool(body.get("loaded"))


def unload(base, deadline_s, dry):
    """-> 'unloaded' / 'not loaded' / 'busy' / 'unsupported' / 'down'"""
    end = time.time() + deadline_s
    while True:
        if dry:
            log("[dry-run] 会调用 POST %s/v1/unload" % base)
            return "dry"
        status, body = call(base.rstrip("/") + "/v1/unload?wait=0", "POST", timeout=180)
        if status is None:
            return "down"
        state = body.get("status") if isinstance(body, dict) else None
        if status == 200:
            return state or "unloaded"
        if status in (409, 423) or state == "busy":
            if time.time() >= end:
                return "busy"
            log("有请求在跑，%.0f 秒后重试让路" % 5)
            time.sleep(5)
            continue
        return "error %s %s" % (status, str(body)[:120])


def load_now(base):
    log("开始把模型装回来（约 90-100 秒）...")
    t = time.time()
    status, body = call(base.rstrip("/") + "/v1/load", "POST", timeout=600)
    if status == 200:
        log("模型已重新加载，用时 %.0f 秒" % (time.time() - t))
    else:
        log("重新加载失败：%s %s" % (status, str(body)[:160]))


def pid_alive(pid):
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "PID eq %d" % pid, "/NH"],
            capture_output=True, timeout=5,
        ).stdout.decode("utf-8", "replace")
        return str(pid) in out
    except Exception:
        return False


def stop_running():
    if not os.path.exists(PID_PATH):
        print("没有找到正在运行的实例（%s 不存在）" % PID_PATH)
        return 0
    try:
        pid = int(open(PID_PATH, encoding="utf-8").read().strip())
    except (ValueError, OSError):
        os.remove(PID_PATH)
        print("pid 文件损坏，已删除")
        return 0
    if not pid_alive(pid):
        os.remove(PID_PATH)
        print("实例 %d 已经不在运行，已清理 pid 文件" % pid)
        return 0
    subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
    try:
        os.remove(PID_PATH)
    except OSError:
        pass
    print("已停止守护进程 %d" % pid)
    return 0


def main():
    ap = argparse.ArgumentParser(description="给 ComfyUI / 无界工作台自动让出显存")
    ap.add_argument("--strata", default="http://127.0.0.1:18180", help="Strata 服务地址")
    ap.add_argument("--comfy", default="http://127.0.0.1:8188", help="ComfyUI 地址（无界工作台默认 8188）")
    ap.add_argument("--interval", type=float, default=3.0, help="探测间隔秒")
    ap.add_argument("--wait", type=float, default=120.0, help="遇到请求在跑时，最多等多久再让")
    ap.add_argument("--preload", action="store_true", help="ComfyUI 关掉后自动把模型装回来")
    ap.add_argument("--preload-delay", type=float, default=20.0, help="ComfyUI 关闭后等多久才装回")
    ap.add_argument("--once", action="store_true", help="只探测一轮就退出")
    ap.add_argument("--dry-run", action="store_true", help="只打印，不真的卸载")
    ap.add_argument("--stop", action="store_true", help="停止常驻实例")
    a = ap.parse_args()

    if a.stop:
        return stop_running()

    if not a.once:
        if os.path.exists(PID_PATH):
            try:
                old = int(open(PID_PATH, encoding="utf-8").read().strip())
            except (ValueError, OSError):
                old = 0
            if old and pid_alive(old):
                log("已有守护进程在跑（PID %d），不重复启动" % old)
                return 0
        os.makedirs(os.path.dirname(PID_PATH), exist_ok=True)
        with open(PID_PATH, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
        log("守护启动：comfy=%s  strata=%s  间隔=%.0fs  preload=%s"
            % (a.comfy, a.strata, a.interval, "on" if a.preload else "off"))

    comfy_down_at = None
    reloading = threading.Event()
    last_note = None
    last_unload_at = None

    def note(state, text):
        """状态只在变化时打一行，既能看到"它在盯着"，又不会 3 秒刷一次屏。"""
        nonlocal last_note
        if state != last_note:
            last_note = state
            log(text)

    while True:
        if os.path.exists(PAUSE_PATH):
            note("paused", "已暂停（logs\\guard.pause 存在）：不自动让路，画布开着也能一直用文本")
            if a.once:
                break
            time.sleep(max(1.0, a.interval))
            continue
        up = comfy_up(a.comfy)
        if up:
            comfy_down_at = None
            loaded = strata_loaded(a.strata)
            if loaded is None:
                note("strata-down", "Strata 没响应（%s），跳过一次" % a.strata)
            elif loaded:
                note("comfy-up-loaded", "检测到 ComfyUI 在跑，Strata 还占着卡 -> 让出显存")
                res = unload(a.strata, a.wait, a.dry_run)
                log("让路结果：%s" % res)
                if res in ("unloaded", "not loaded", "dry"):
                    last_note = "comfy-up-unloaded"
                    now = time.time()
                    if last_unload_at and now - last_unload_at < 600:
                        log("提示：ComfyUI 开着的时候你在用文本，模型刚被装回又被卸掉；"
                            "这样每轮都要等约 95 秒，建议关掉画布再聊")
                    last_unload_at = now
            else:
                note("comfy-up-unloaded", "ComfyUI 在跑，Strata 已卸载（无需动作）")
            if a.once:
                break
        else:
            note("comfy-down", "ComfyUI 未在运行（%s），等待中" % a.comfy)
            if comfy_down_at is None:
                comfy_down_at = time.time()
            if a.preload and not reloading.is_set() and time.time() - comfy_down_at >= a.preload_delay:
                if strata_loaded(a.strata) is False:
                    def worker():
                        try:
                            load_now(a.strata)
                        finally:
                            reloading.clear()
                    reloading.set()
                    threading.Thread(target=worker, daemon=True).start()
            if a.once:
                log("ComfyUI 未启动（%s），无事可做" % a.comfy)
                break
        time.sleep(max(1.0, a.interval))

    if not a.once and os.path.exists(PID_PATH):
        try:
            os.remove(PID_PATH)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception:                                  # pythonw 下没有 stderr，异常必须自己写文件
        import traceback
        log("崩溃：" + " | ".join(traceback.format_exc().splitlines())[:900])
        sys.exit(1)

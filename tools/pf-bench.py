# -*- coding: utf-8 -*-
"""pf-bench.py -- 用真实 290K 提示词量「冷预填」与「长上下文解码」。

和 ab-decode.py 的区别：ab-decode 的样本只有 4213 token，prefill 只占几秒，
量不出预填类开关的效果；这里直接吃 test-prompt-290k.txt 全文（约 8 万 token），
一次请求同时给出：
    · 冷 prefill：prompt N tokens = 0 reused + N read in X ms (Y tok/s)
    · 长上下文解码：N generated in Z ms (W tok/s)
    · 第二次请求的复用路径：reused N / M, X ms

    python pf-bench.py --config strata-gyro-s-256k-v3.json --label 基线
    python pf-bench.py --config X.json --label 臂1 --env STRATA_PREFILL_CPU_SHARE=auto

每个臂 env 会被写进该臂自己的临时配置（含独立 log 路径），所以各臂日志不会混。
"""
from __future__ import annotations

import argparse, json, os, re, subprocess, sys, time
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(ROOT, "python", "python.exe")
SRV = os.path.join(ROOT, "serve", "server.py")
PROMPT_FILE = os.path.join(ROOT, "test-prompt-290k.txt")
LOGDIR = os.path.join(ROOT, "logs")

SELF_CERT = re.compile(
    r"pin by need|CPU prefill share|cpu share|checkpoint|CKPT|exchange|rotate|"
    r"PCIe share|ranked pairs|prefill", re.I)


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def http(url: str, payload: dict | None = None, timeout: float = 3600.0) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def stop_all() -> None:
    ps = ("powershell -NoProfile -Command \"Get-Process strata -ErrorAction SilentlyContinue | "
          "Stop-Process -Force -ErrorAction SilentlyContinue; "
          "Get-CimInstance Win32_Process -Filter \\\"Name='python.exe'\\\" | "
          "Where-Object { $_.CommandLine -like '*server.py*' } | "
          "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }\"")
    subprocess.run(ps, shell=True, capture_output=True)
    for _ in range(60):
        time.sleep(1)
        out = subprocess.run('tasklist /FI "IMAGENAME eq strata.exe" /NH', shell=True,
                             capture_output=True)
        if b"strata.exe" not in out.stdout:
            return
    log("警告：strata.exe 还在，继续等 10 s")
    time.sleep(10)


def make_arm_config(src: str, label: str, envs: dict[str, str]) -> str:
    """把这一臂的 env 写进独立配置，返回临时配置路径。"""
    c = json.load(open(src, encoding="utf-8"))
    c.setdefault("env", {})
    c["env"].update(envs)
    safe = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]", "_", label)[:40]
    c["log"] = os.path.join(LOGDIR, f"pf-{safe}.log")
    p = os.path.join(ROOT, f"_pf_{safe}.json")
    json.dump(c, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return p


def start(cfg_path: str, port: int) -> subprocess.Popen:
    cfg = json.load(open(cfg_path, encoding="utf-8"))
    env = os.environ.copy()
    env.update({"STRATA_DATA_DIR": ROOT, "NO_PROXY": "127.0.0.1,localhost",
                "no_proxy": "127.0.0.1,localhost", "PYTHONUTF8": "1", "PYTHONPATH": ""})
    for k, v in (cfg.get("env") or {}).items():
        env[k] = str(v)
    logf = open(os.path.join(LOGDIR, "pf-run.log"), "ab")
    cmd = [PY, "-u", SRV, "--engine", "strata", "--config", os.path.basename(cfg_path),
           "--port", str(port)]
    log("启动：" + " ".join(cmd))
    p = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)
    t0 = time.time()
    while time.time() - t0 < 420:
        time.sleep(5)
        try:
            if http(f"http://127.0.0.1:{port}/health", timeout=5):
                log(f"就绪，用 {time.time()-t0:.0f} s")
                return p
        except Exception:
            pass
        if p.poll() is not None:
            raise SystemExit("server.py 退出了，看 logs/pf-run.log")
    raise SystemExit("420 s 内没就绪")


def grab(path: str, pattern: str, n: int = 3) -> list[str]:
    try:
        lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
    except OSError:
        return []
    hit = [l for l in lines if re.search(pattern, l, re.I)]
    return hit[-n:]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--label", default="arm")
    ap.add_argument("--env", action="append", default=[], help="K=V，可重复")
    ap.add_argument("--max-tokens", type=int, default=200)
    ap.add_argument("--port", type=int, default=18180)
    a = ap.parse_args()

    envs = {}
    for kv in a.env:
        k, _, v = kv.partition("=")
        envs[k] = v

    arm_cfg = make_arm_config(a.config, a.label, envs)
    logpath = json.load(open(arm_cfg, encoding="utf-8"))["log"]
    log(f"臂={a.label}  env={envs or '(无)'}  log={os.path.basename(logpath)}")

    marker = 0
    if os.path.exists(logpath):
        marker = os.path.getsize(logpath)

    stop_all()
    time.sleep(25)
    p = start(arm_cfg, a.port)
    base = f"http://127.0.0.1:{a.port}"
    try:
        mid = http(f"{base}/v1/models", timeout=20)["data"][0]["id"]
        body = open(PROMPT_FILE, encoding="utf-8", errors="replace").read()
        msgs = [{"role": "system", "content": body},
                {"role": "user", "content": "按上面这套规范，输出第 1 章的 6 步执行清单。"}]
        log(f"提示词 {len(body)} 字符；发出第一个请求（冷预填）…")
        t0 = time.time()
        r1 = http(f"{base}/v1/chat/completions", {
            "model": mid, "messages": msgs, "max_tokens": a.max_tokens,
            "temperature": 0, "stream": False})
        dt1 = time.time() - t0
        u1 = r1.get("usage") or {}
        txt = (r1.get("choices") or [{}])[0].get("message", {}).get("content", "") or ""
        log(f"req1 完成：墙钟 {dt1:.1f} s，prompt {u1.get('prompt_tokens')} tok，"
            f"completion {u1.get('completion_tokens')} tok")

        # 第二次：验证复用路径（只多几个 token）
        msgs2 = msgs + [{"role": "assistant", "content": txt},
                        {"role": "user", "content": "第 3 步再展开一点。"}]
        t0 = time.time()
        r2 = http(f"{base}/v1/chat/completions", {
            "model": mid, "messages": msgs2, "max_tokens": 32,
            "temperature": 0, "stream": False})
        dt2 = time.time() - t0
        log(f"req2（复用）完成：墙钟 {dt2:.1f} s")
        time.sleep(3)
    finally:
        stop_all()

    print()
    print(f"=== {a.label} ===")
    print(f"  req1 墙钟            {dt1:8.1f} s")
    for l in grab(logpath, r"prompt \d+ tokens = \d+ reused"):
        print("  " + re.sub(r"^strata serve: ", "", l).strip())
    for l in grab(logpath, r"hit rate|drafts accepted|suffix drafts"):
        print("  " + re.sub(r"^strata serve: ", "", l).strip())
    print("  --- 各开关的自证行 ---")
    seen = set()
    for l in grab(logpath, SELF_CERT.pattern, 40):
        s = l.strip()
        if s in seen:
            continue
        seen.add(s)
        print("  " + s[:190])


if __name__ == "__main__":
    main()

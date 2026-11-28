# -*- coding: utf-8 -*-
"""ab-decode.py -- 同一段固定文本，逐配置重启引擎并量解码速度。

    python ab-decode.py --nostart --label 现值          # 量正在跑的那一套，不重启
    python ab-decode.py --config X.json --label spec0   # 停旧的、起这套、再量
    python ab-decode.py --config X.json --rounds 3 --max-tokens 400

每轮都记：墙钟 tok/s、引擎自报 tok/s、命中率、草稿接受、请求开始时剩余 VRAM。
greedy（temperature 0）+ 固定 prompt，各配置生成同一串 token，差距才归因到参数。
"""
from __future__ import annotations

import argparse, json, os, re, subprocess, sys, time
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(ROOT, "python", "python.exe")
SRV = os.path.join(ROOT, "serve", "server.py")
PROMPT_FILE = os.path.join(ROOT, "test-prompt-290k.txt")


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def http(url: str, payload: dict | None = None, timeout: float = 1800.0) -> dict:
    data = None
    headers = {"Content-Type": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers=headers)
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


def start(cfg_path: str, port: int) -> subprocess.Popen:
    cfg = json.load(open(cfg_path, encoding="utf-8"))
    env = os.environ.copy()
    env.update({
        "STRATA_DATA_DIR": ROOT,
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
        "PYTHONUTF8": "1",
        "PYTHONPATH": "",
    })
    for k, v in (cfg.get("env") or {}).items():
        env[k] = str(v)
    logf = open(os.path.join(ROOT, "logs", "ab-run.log"), "ab")
    cmd = [PY, "-u", SRV, "--engine", "strata", "--config", os.path.basename(cfg_path),
           "--port", str(port)]
    log("启动：" + " ".join(cmd))
    p = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)
    t0 = time.time()
    while time.time() - t0 < 420:
        time.sleep(5)
        try:
            h = http(f"http://127.0.0.1:{port}/health", timeout=5)
            if h:
                log(f"就绪，用 {time.time()-t0:.0f} s")
                return p
        except Exception:
            pass
        if p.poll() is not None:
            raise SystemExit("server.py 退出了，看 logs/ab-run.log")
    raise SystemExit("420 s 内没就绪")


def make_prompt(chars: int = 7000) -> list[dict]:
    with open(PROMPT_FILE, encoding="utf-8", errors="replace") as f:
        body = f.read()[:chars]
    return [
        {"role": "system", "content": body},
        {"role": "user", "content":
         "按上面这套规范，给出一个章节的完整执行清单，分 6 步，每步写清输入、产出与验收标准。"},
    ]


def tail(path: str, n: int = 40) -> list[str]:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.readlines()[-n:]
    except OSError:
        return []


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config")
    ap.add_argument("--nostart", action="store_true")
    ap.add_argument("--label", default="run")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--max-tokens", type=int, default=400)
    ap.add_argument("--port", type=int, default=18180)
    a = ap.parse_args()

    if not a.nostart:
        if not a.config:
            raise SystemExit("要么给 --config，要么加 --nostart")
        stop_all()
        time.sleep(25)          # 等 WDDM 真正还回显存，否则 auto 尺寸被上一轮污染
        start(a.config, a.port)

    base = f"http://127.0.0.1:{a.port}"
    models = http(f"{base}/v1/models", timeout=20)
    mid = models["data"][0]["id"]
    log(f"model={mid}")

    msgs = make_prompt()
    rows = []
    for i in range(1, a.rounds + 1):
        t0 = time.time()
        r = http(f"{base}/v1/chat/completions", {
            "model": mid, "messages": msgs, "max_tokens": a.max_tokens,
            "temperature": 0, "stream": False,
        })
        dt = time.time() - t0
        u = r.get("usage") or {}
        ct = u.get("completion_tokens") or 0
        pt = u.get("prompt_tokens") or 0
        tps = ct / dt if dt > 0 else 0
        rows.append((i, pt, ct, dt, tps))
        log(f"round {i}: prompt {pt} tok, 生成 {ct} tok, {dt:.1f} s -> {tps:.2f} tok/s")

    good = [x[4] for x in rows[1:]] or [rows[-1][4]]
    med = sorted(good)[len(good) // 2]
    print()
    print(f"=== {a.label} ===")
    for i, pt, ct, dt, tps in rows:
        print(f"  r{i}: {ct:>4} tok / {dt:>7.1f} s = {tps:>6.2f} tok/s")
    print(f"  稳态中位： {med:.2f} tok/s")

    if a.config:
        cfg = json.load(open(a.config, encoding="utf-8"))
        lg = cfg.get("log")
        if lg and os.path.exists(lg):
            print("\n--- 引擎日志尾部 ---")
            for line in tail(lg, 26):
                if re.search(r"generated|hit rate|VRAM free|drafts|slots|resident RAM|PCIe share", line):
                    print("  " + line.rstrip())


if __name__ == "__main__":
    main()

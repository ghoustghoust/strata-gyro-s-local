# -*- coding: utf-8 -*-
"""conv-probe.py -- 测 conversation cache 到底有没有在工作。

为什么要 A -> B -> A：
  prompt-cache 是「前缀匹配」，只要 system 相同它就能复用，所以单纯「同一份
  长 system + 不同提问」测不出 conversation cache 的价值。
  真正测的是「两个不同的长前缀来回切」：
    req1  system=A + Q   -> 冷 prefill，结束后应把 A 的 K/V park 起来
    req2  system=B + Q   -> 前缀立刻分叉，另一份冷 prefill，会把 prompt-cache 顶掉
    req3  system=A + Q   -> 若 conversation cache 生效应 borrow 回来（秒级）；
                            否则重付一次完整 prefill
  这正是 Cherry Studio 里在多个长 system prompt 的 agent 会话之间来回切的场景。

用法：
    python conv-probe.py --config strata-gyro-s-256k-v3.json --label base
    python conv-probe.py --config ... --label mf512 --env STRATA_X=1 --arg "--conversation-cache-min-free-mib 512"
"""
from __future__ import annotations

import argparse, json, os, re, subprocess, sys, time
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(ROOT, "python", "python.exe")
SRV = os.path.join(ROOT, "serve", "server.py")
PROMPT_FILE = os.path.join(ROOT, "test-prompt-290k.txt")
LOGDIR = os.path.join(ROOT, "logs")

CONV = re.compile(r"conversation cache|park|borrow", re.I)


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def http(url, payload=None, timeout=3600.0):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def stop_all():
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
    time.sleep(10)


def make_cfg(src, label, envs, extra_args):
    c = json.load(open(src, encoding="utf-8"))
    c.setdefault("env", {})
    c["env"].update(envs)
    if extra_args:
        c["args"] = list(c.get("args") or []) + extra_args
    safe = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]", "_", label)[:36]
    c["log"] = os.path.join(LOGDIR, f"cv-{safe}.log")
    p = os.path.join(ROOT, f"_cv_{safe}.json")
    json.dump(c, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return p


def start(cfg_path, port):
    cfg = json.load(open(cfg_path, encoding="utf-8"))
    env = os.environ.copy()
    env.update({"STRATA_DATA_DIR": ROOT, "NO_PROXY": "127.0.0.1,localhost",
                "no_proxy": "127.0.0.1,localhost", "PYTHONUTF8": "1", "PYTHONPATH": ""})
    for k, v in (cfg.get("env") or {}).items():
        env[k] = str(v)
    logf = open(os.path.join(LOGDIR, "cv-run.log"), "ab")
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
            raise SystemExit("server.py 退出了，看 logs/cv-run.log")
    raise SystemExit("420 s 内没就绪")


def tail_from(path, offset):
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            return f.read().decode("utf-8", errors="replace").splitlines(), f.tell()
    except OSError:
        return [], offset


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--label", default="base")
    ap.add_argument("--env", action="append", default=[])
    ap.add_argument("--arg", action="append", default=[], help="追加引擎参数，如 '--conversation-cache-min-free-mib 512'")
    ap.add_argument("--max-tokens", type=int, default=24)
    ap.add_argument("--port", type=int, default=18180)
    ap.add_argument("--seq", default="ABA", help="请求序列，A/B 两种长前缀交替，如 ABAB")
    a = ap.parse_args()

    envs = {}
    for kv in a.env:
        k, _, v = kv.partition("=")
        envs[k] = v
    extra = []
    for s in a.arg:
        extra.extend(s.split())

    cfg = make_cfg(a.config, a.label, envs, extra)
    logpath = json.load(open(cfg, encoding="utf-8"))["log"]
    log(f"臂={a.label} env={envs or '(无)'} 追加参数={extra or '(无)'}")

    if os.path.exists(logpath):
        os.remove(logpath)          # 每臂干净日志
    stop_all()
    time.sleep(25)
    p = start(cfg, a.port)
    base = f"http://127.0.0.1:{a.port}"
    off = 0

    try:
        mid = http(f"{base}/v1/models", timeout=20)["data"][0]["id"]
        A = open(PROMPT_FILE, encoding="utf-8", errors="replace").read()
        # B：在开头插一句，令 token 前缀立刻分叉
        B = "【这是另一套完全不同的写作规范，用于测试会话缓存。】\n\n" + A

        results = []
        plan = [(f"req{i+1} {c}", A if c == "A" else B) for i, c in enumerate(a.seq.upper())]
        for name, sysmsg in plan:
            msgs = [{"role": "system", "content": sysmsg},
                    {"role": "user", "content": "输出第 1 章的 6 步执行清单。"}]
            t0 = time.time()
            r = http(f"{base}/v1/chat/completions", {
                "model": mid, "messages": msgs, "max_tokens": a.max_tokens,
                "temperature": 0, "stream": False})
            dt = time.time() - t0
            u = r.get("usage") or {}
            log(f"{name}：墙钟 {dt:.1f} s  prompt {u.get('prompt_tokens')} tok")
            time.sleep(3)
            new, off = tail_from(logpath, off)
            for l in new:
                if re.search(r"prompt \d+ tokens = \d+ reused", l):
                    print("    " + re.sub(r"^strata serve: ", "", l).strip()[:150])
                if CONV.search(l):
                    print("    " + l.strip()[:190])
            results.append((name, dt))

        print()
        print(f"=== {a.label} 汇总 ===")
        for n, d in results:
            print(f"  {n:16} {d:8.1f} s")
    finally:
        stop_all()

    print()
    print("=== 本臂所有 conversation/park/borrow 行 ===")
    lines = [l for l in open(logpath, encoding="utf-8", errors="replace").read().splitlines()
             if CONV.search(l)]
    if not lines:
        print("  （一行都没有 —— 说明引擎连尝试都没做）")
    seen = set()
    for l in lines:
        s = re.sub(r"^\S+ \S+ ", "", l.strip())[:200]
        if s in seen:
            continue
        seen.add(s)
        print("  " + s)


if __name__ == "__main__":
    main()

# Strata 本机调优实录 · RTX 5060 Ti 8 GB

> 在 **8 GB 显存 + 32 GB 内存** 的消费级机器上，让 Qwen3.8-Flash-Next-Gyro-S（TQ1_0、256K 上下文、专家 MoE）从「能用」跑到「好用」：**解码 16.99 → 23.4 tok/s（+38%）**，**切回旧会话 147 s → 2.5 s（59×）**。
>
> 本仓库记录的是**过程与证据**，不是理论上限。所有数字都来自这台机器上的实测，噪声底、失败方向、仪器缺陷一并留档 —— 包括我自己测错的那几次。

![解码速度](assets/chart-decode.png)

---

## 一、结果速览

| 指标 | 起点 | 现在 | 变化 |
|---|---|---|---|
| 解码（生成）速度 | 16.99 tok/s | **22.0 – 23.4 tok/s** | **+38%** |
| 冷 prefill（79,421 token） | 144.7 s | 144.7 s / 548.8 tok/s | 0（瓶颈未解，见 §6） |
| 切回旧会话（同前缀 79K） | 147.3 s | **2.5 s** | **59×** |
| A→B→A 总时长 | 446.6 s | **323.6 s** | **−27.5%** |
| 专家驻留 | auto 漂移 | 23.3 – 23.9 GiB（钉死 1152 槽） | 可复现 |
| 显存占用 | — | 6573 / 8518 MiB | 余量 267 MiB |

三个核心动作：**槽位钉死**、**砍掉空转的投机解码**、**强开 conversation cache**。其余十多个方向全部失败，失败原因在 [`docs/调优结论与失败方向.md`](docs/调优结论与失败方向.md)。

---

## 二、硬件与版本

| 项 | 值 |
|---|---|
| GPU | NVIDIA GeForce RTX 5060 Ti，8151 MiB，compute capability 12.0 |
| CPU | Intel Ultra 5 225F（10 逻辑核，引擎用 9 个 pool worker + 1 个 host） |
| 内存 | 32 GB（实测可用 31.6 GiB） |
| 模型 | Qwen3.8-Flash-Next-Gyro-S-abliterated，TQ1_0，58.5 GB |
| Pack | `gyro-s-abl`（专家分片 24 GiB）+ `mmproj-F16`（识图，0.9 GB） |
| 引擎 | Strata 0.2.10 / engine 0.1.56 (cuda13)，commit `c5ab5d4` |
| 存储 | 模型与 pack 在 D:（USB SSD，实测顺序读 4.4–5.7 GB/s 池带宽） |

> 整套配置的前提是「模型比内存大、内存比显存大得多」：58 GB 权重靠 SSD 流式，24 GiB 专家常驻 RAM，8 GB 显存只装得下 1152 个专家槽。

---

## 三、演示效果

### 3.1 会话切换：从「每次重算」到「秒回」

两份 79K token 的长系统提示词，序列 A → B → A：

| 配置 | 请求 A | 请求 B | 切回 A | 说明 |
|---|---|---|---|---|
| 引擎默认 | 152.3 s | 147.0 s | **147.3 s** | conversation cache 从未生效 |
| 本仓库 v4 | 156.4 s | 164.7 s | **2.5 s** | parked 1.196 GiB / 874 ms |

![会话缓存](assets/chart-conv-cache.png)

默认配置下引擎自己打印 `conversation cache off: not enough free RAM to park conversations` —— 45 份历史日志里一条 park 记录都没有，等于**从来没工作过**。显式给 `--conversation-cache-mib 2048` 才强开（引擎原话：`asks for one anyway`）。

### 3.2 识图

`assets/vision-input.png` 是用于验证视觉通路的输入样例，服务端由 `strata-vision.exe` + `mmproj-F16.gguf`（0.9 GB，走 CPU）处理，健康检查中 `images: true` 才算通路正常。

```bash
curl -s http://127.0.0.1:18180/health
# {"status":"ok","model":"gyro-s-vision-256k","images":true, ...}
```

![识图样例输入](assets/vision-input.png)

> 说明：本仓库**没有**聊天界面截图 —— 客户端是本地桌面应用，作者未保留界面图，这里不放生成图冒充截图。图表全部由 `docs/A-B实测.csv` 的真实数据绘制。

### 3.3 prefill 的硬瓶颈（未解决，但已定量）

![专家驻留与 prefill](assets/chart-resident-prefill.png)

因果链在日志里是闭合的：

```
expert-cache 只有 1152 槽  →  提示路径只能按 chunk 1792 读（引擎自报 small expert cache）
23.7 GiB 专家被 VirtualLock  →  页缓存可用 0.0 GiB（file tier 是无缓冲读）
→  每 32K token 从盘上读 8.4 GB  →  冷 prefill 卡在 548 tok/s
```

---

## 四、关键参数

生产配置：[`config/strata-gyro-s-256k-v4.json`](config/strata-gyro-s-256k-v4.json)，启动脚本 [`scripts/1-start-gyroS-256k-v4.bat`](scripts/1-start-gyroS-256k-v4.bat)。

### 4.1 决定解码速度

| 参数 | 值 | 为什么是这个值 |
|---|---|---|
| `--expert-cache` | `1152` | **必须钉死**。`auto` 在同机同配置下先后给过 1008 / 1392 / 528 槽，命中率 56–77% 乱跳，任何用 auto 做的 A/B 都是无效实验。960 槽实测 20.35–21.84，仍慢于 1152 |
| `--expert-cache-per-layer` | 开 | 按层分配，长上下文时不会一次性把槽吃光 |
| `--vram-reserve-mib` | `128` | 给驱动留活口。给到 832 反而把缓存压到 576 槽（16.82 tok/s，比基线还慢） |
| `--spec` | `2` | 原生 IQ pack 硬性要求 ≥ 2 |
| `--suffix-draft` / `--lookup-max-t` | `3` / `12` | 中文场景 MTP 的 `draft_vocab` 是英文子集，几乎不出草稿；`--spec 4` + `--suffix-draft 0` 会变成 `drafts 0 of 0` 纯空转，白占验证窗 |
| `--kv` | `k8v4` | 256K 上下文下显存与质量的折中，**不要动** |
| `--kv-grow` | 开 | 按实际 cell 付费。`kv-resident` 会直接吃专家槽，实测命中率与解码双降 |

### 4.2 决定 prefill

| 参数 | 值 | 说明 |
|---|---|---|
| `--prefill` | `auto` | 当前 chunk 落到 1792 —— 这是瓶颈本身，不是可调项 |
| `--pcie-frac` | `0.6` | 引擎默认从 0.15 起步（假设 CPU 池 36 GB/s，本机实测只有 4.4–5.7 GB/s），随后自己爬到 0.55–0.60。写死 0.6 只是跳过错误起始段，收益 +2%，在噪声内 |
| `STRATA_RESIDENT_HEADROOM_GIB` | `0.5` | **越小越快**（违反直觉）：它是直接从专家 arena 扣的内存。0.5→473.8、1.0→451.9、1.5→315.4 tok/s（取慢值），且高于 0.5 会把 852 个借驻槽全部挤出去（`852/926 → 0/926`） |
| `--ram-keep-gib 3` | 保留但**无效** | 引擎 help 原文：`STRATA_RESIDENT_HEADROOM_GIB, when set, decides the headroom instead` —— 上面的 env 一旦存在，这个参数就是死的 |

### 4.3 决定会话切换

| 参数 | 值 | 说明 |
|---|---|---|
| `--conversation-cache-mib` | `2048` | 能装下一份 1196 MiB 快照的**最小**值。给 4096 反而启动时多吃内存，park 时只剩 16 MiB，四个请求零成功 |
| `--conversation-cache-min-free-mib` | `512` | 低于这个水位自动 skip parking（内存被别的应用吃到 96–98% 时的保护） |
| `--prompt-cache` | `2` | 快照的主要成分是 prompt-cache 检查点而非 KV。6 → 2 让快照 1648 → 1196 MiB，首请求 175.3 → 156.4 s |

### 4.4 其余

| 参数 | 值 | 说明 |
|---|---|---|
| `--max-context` | `262144` | 256K |
| `--vision` | 开 | 识图通路（+0.9 GiB RAM） |
| `--ple-io` | `direct` | PLE 表 26.8 GiB，32 GB 机器装不下 `ram` |
| `STRATA_ROUTE_PRIOR` | `0.5` | 专家路由先验强度 |

---

## 五、方法论：先量噪声，再谈优化

这部分比参数更重要。**没有噪声底的 A/B 是在读随机数。**

| 指标 | 噪声底 | 采集方式 |
|---|---|---|
| 解码 | **±3%** | 同会话两轮差 1.2%，跨会话同配置差 5.8% |
| prefill | **±8%** | 同臂同配置两次冷启动实测差 **15.8%**（548.8 vs 473.8） |

由此定下的三条纪律：

1. 低于噪声底的差异一律记「**未确立**」，不写进结论。
2. prefill 类实验**每臂必须两次独立冷启动**，取快慢两值；单臂 n=1 不可判。
3. 每次实验必须同时记录 **resident GiB + file set GiB**，否则数据无法解释。

配套工具（`tools/`）：

| 脚本 | 用途 |
|---|---|
| `ab-decode.py` | 固定 prompt + greedy + 3 轮，输出稳态 tok/s（`--nostart` 可复用已启动的服务） |
| `pf-bench.py` | 真实 290K 提示词测冷 prefill，`--env K=V` 可逐臂注入环境变量 |
| `conv-probe.py` | A→B→A 会话切换探针，`--seq ABAB` 走完整序列 |
| `strata_guard.py` | 与 ComfyUI 共存时的显存让路/回收守卫 |

---

## 六、失败方向（摘要）

完整版含引擎原文证据：[`docs/调优结论与失败方向.md`](docs/调优结论与失败方向.md)；逐臂数据 87 行：[`docs/A-B实测.csv`](docs/A-B实测.csv)；90 项参数手册逐条核对：[`docs/参数表.csv`](docs/参数表.csv)。

| # | 尝试 | 结论与原因 |
|---|---|---|
| 1 | 用 `--expert-cache auto` 让引擎自己找最优 | 不可复现，1008/1392/528 三种槽位随机出现 |
| 2 | 把 expert-cache 开到很大 | 卡太满，驱动把显存页换到系统 RAM，解码反而掉到 13.3–14.7 |
| 3 | `--spec 4` 投机解码 | 没装草稿模型 + `--suffix-draft 0` ⇒ `drafts 0 of 0` 纯空转 |
| 4 | `--vram-reserve-mib 832` 求稳 | 方向反了，缓存被压到 576 槽 |
| 5 | `--kv-resident` | 吃专家槽，命中率与解码双降 |
| 6 | `STRATA_PREFILL_CPU_SHARE=auto` | **−7.2%**，引擎自己也警告「RAM 只剩 2.6 GiB，这个开关会拖慢」 |
| 7 | `STRATA_PIN_BY_NEED=1` | `1128 of 24576` ≈ 已有 1152 槽，净增为零 |
| 8 | `STRATA_EXCHANGE_ROTATE=1` | 根本没装上：`requires a fully mapped/pinned RAM complement`，我们走 arena 模式 |
| 9 | 加大 headroom 给页缓存腾地方 | 前提错（file tier 无缓冲读）+ 方向反（直接从 arena 扣内存） |
| 10 | `--conversation-cache-mib 4096` | 预算越大启动预留越多，park 时只剩 16 MiB，四次全失败 |
| 11 | 关后台应用腾内存显存 | strata 自身 23.5 GiB，第二名才 0.93 GiB，全关只省约 100 MB |
| 12 | 按 0.1.43.1 时期的旧文档调参 | `--ram-keep-gib` 已死、`--host-core` 混合核限制已变、缓存默认值全变 |

---

## 七、快速开始

```bash
# 1. 克隆
git clone https://github.com/ghoustghoust/strata-gyro-s-local.git
cd strata-gyro-s-local

# 2. 准备环境变量（真实 .env 不入库）
cp .env.example .env

# 3. 按自己的路径改配置与启动脚本里的绝对路径
#    config/strata-gyro-s-256k-v4.json  ← exe / pack / native / mmproj 四处
#    scripts/1-start-gyroS-256k-v4.bat  ← cd /d、PY、SRV、CFG

# 4. 启动（Windows，双击即可；bat 内自带 pause）
scripts\1-start-gyroS-256k-v4.bat

# 5. 验证
curl -s http://127.0.0.1:18180/health
```

前置条件：Strata 0.2.10（engine 0.1.56 cuda13）发布包、对应 pack 与 GGUF 权重。**权重不进本仓库**（58 GB，`.gitignore` 已排除）。

> 启动约 90–120 s：约 23 GiB 专家进 RAM，识图再占 0.9 GiB。启动后保持 ≥2 GiB 空闲内存，否则 conversation parking 会被自动跳过（这是保护，不是 bug）。

---

## 八、仓库结构

```
.
├── config/      # 生产配置（v4）与一级回滚（v3）
├── scripts/     # 启动 / 停机 / ComfyUI 让路 / 模型热重载
├── tools/       # 解码 A/B、prefill 压测、会话切换探针、显存守卫
├── docs/        # 失败方向、引擎自证行、逐臂数据、参数判定表
├── assets/      # 图表与识图样例
├── .env.example # 环境变量模板（真实 .env 已 gitignore）
└── README.md
```

---

## 九、边界与免责

- 所有结论**只对本机配置成立**：8 GB 卡 + 32 GB 内存 + USB SSD。换机器、换 pack、换量化等级都需要重测。
- prefill 那个瓶颈**没有解决**。已确认真正的自变量不是任何开关，而是「专家实际进 RAM 的 GiB」，而 24 GiB 专家 vs 32 GiB 内存是硬约束。
- 三条尚未验证的线：`--resident-budget-gib`（把 `852 of 926` 推满）、`STRATA_PF_SMALL=0` / `STRATA_PF_FUSED`、`STRATA_PREFILL_LAYER_MAJOR`。
- 上游引擎更新到 0.1.57 后，`--pcie-frac` 的 auto 规则被重写、NVIDIA cc≥8.0 的 chunk 上限提到 32768 —— 本仓库的调参结论在升级后**需要重新校准**。
- 引擎与模型版权归上游（[Niko1221/Strata](https://github.com/Niko1221/Strata)）。本仓库只包含配置、脚本与实测记录。

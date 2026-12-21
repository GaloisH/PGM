# PGM 代码指南 · F0–F2.1+

PGM 检查一组插件配置修改能否保留原有工具行为，并改善指定任务的结果。**F0 生成可回放的候选快照，F1 验证候选、定位功能退化并决定是否接受。** 当前实现独立位于 `pgm/`。

**当前入口**　用 `python -m pgm.agent` 在 SWE-bench Verified 上自主定位、编辑和测试，详见第 7 节。F0–F1 保留固定文件回归，F2.1 保留指定路径的分步解题。插件提案仍由调用方提供。

## 代码地图

| 要做的事 | 从哪里读 | 关键接口 |
| --- | --- | --- |
| 接入命令行、解析提案 | [`__main__.py`](__main__.py) | `configure`、`run` |
| 修改初始配置、补丁规则 | [graph.py](graph.py) | `Snapshot`、`initial_graph`、`proposal`、`preview`、`smoke_record` |
| 跟踪一轮决策、定位被移除的操作 | [round.py](round.py) | `run_round`、`_cause`、`_score` |
| 检查工具调用、反例和观测一致性 | [verify.py](verify.py) | `compile_reach`、`difference`、`checked` |
| 修改请求集合、调用外部进程 | [host.py](host.py) | `Request`、`DOMAIN`、`VALIDATION`、`observe`、`Unknown` |
| 追查工具注册、模型解析、内容校验 | [dsh.ts](dsh.ts) | `Catalog.resolveModel`、`observe` |
| 更换 DSH 源码或构建依赖 | [prepare.py](prepare.py)、[pyproject.toml](../pyproject.toml) | `ARCHIVE`、`DEPS`、`PROBE`、`build` |
| 在 Verified 上验收插件修改 | [swe.py](swe.py)、[verified.json](verified.json) | `stage`、`view`、`collect`、`grade`、`scores` |
| 追踪真实多步解题 | [agent.py](agent.py)、[loop.ts](loop.ts) | `evaluate`、`solve`、`messages`、`Bridge.stream` |
| 检查容器和仓库工具 | [repo.py](repo.py) | `repository`、`tools_for`、`execute` |
| 检查 API 费用 | [billing.py](billing.py) | `Budget.reserve`、`Budget.settle`、`complete` |

两条路径共用 `preview()`。F1 的每次重试都从同一个父快照开始。

```text
python -m pgm → run(args) → ops
  ├─ --smoke → smoke_record → preview → preview_smoke.json
  └─ 默认    → run_round
               ├─ preview → difference                 生成候选并查找损失
               ├─ host.observe → dsh.observe → checked  核对父版本和候选
               ├─ 有损失 → _cause → 删除操作后重试，或拒绝
               └─ 无损失 → 比较 _score → 提交或拒绝
```

## 1. 运行入口

从仓库根目录执行，源码包与构建目录均按当前工作目录解析。每次使用新的输出目录。F0 会覆盖同名预览文件，F1 发现已有 `summary.json`、`ledger.jsonl` 或 `snapshots/` 时直接抛出 `FileExistsError`。

### F0 · 预览

只需 Python 3.11+。省略 `--proposal` 时使用内置示例。

```sh
python -m pgm --smoke --run-dir artifacts/runs/preview
```

生成 `artifacts/runs/preview/preview_smoke.json`，包含父快照、操作列表和候选快照。此时没有调用 DSH、计算收益或提交版本。

### F1 · 验证并决策

准备 Node.js、npm 和本地源码包 `artifacts/archive/DSH-5cbf6b8d.zip`（未纳入 Git，压缩包根目录含 `packages/`）。建议使用 DSH 声明的 Node.js 版本 `^24.22.3 || >=26.13.1`。附件存储需要文件系统支持创建硬链接。

```sh
python -m pip install -e ".[pgm,dev]"
python -m pgm.prepare
python -m pgm --proposal artifacts/runs/preview/preview_smoke.json --run-dir artifacts/runs/round
```

[prepare.py](prepare.py) 的 `build()` 解压所需源码，在 `.tmp/pgm-dsh/` 下通过 npm 安装依赖，用 esbuild 将 `dsh.ts` 打包为 `pgm-probe.mjs`。首次使用或修改探针后需重新构建。运行探针无需模型 API 密钥。

构建时需要访问 npm 仓库。`DEPS` 固定了六个直接依赖的版本，传递依赖由 npm 解析。排查版本差异时检查本地 `.tmp/pgm-dsh/package-lock.json`。修改探针请编辑 `pgm/dsh.ts`，重新构建会覆盖生成的脚本。

## 2. F0 如何生成候选

[`__main__.py`](__main__.py) 的 `configure()` 注册参数，`run()` 读取提案并按 `--smoke` 分流。两种模式都从 v1 开始，只采用输入中的 `ops`，重新生成快照。也可以直接将下方 JSON 保存为提案文件。

```json
{
  "ops": [
    {"op": "patch", "plugin_id": "tool-fs", "config_patch": {"read": true}},
    {"op": "patch", "plugin_id": "route-policy", "config_patch": {"low": "text-model"}}
  ]
}
```

### 提案约束

- CLI 顶层必须是包含 `ops` 的 JSON 对象。可附带 `status`、`parent`、`candidate`、`proposer`，这些字段不参与决策。额外字段（如 `gain`）会使提案无效。
- [graph.py](graph.py) 的 `preview()` 要求列表长度为 1–3，目标不可重复。当前仅有两个可编辑节点，因此实际最多两项。每项必须恰好包含示例中的三个键，`op` 只能为 `patch`。
- `config_patch` 是非空对象，可一次修改同一节点的多个字段。布尔值必须使用 JSON 的 `true` 或 `false`。非法操作触发 `ValueError`，不会部分应用。

| 节点 | 字段与取值 | v1 初始状态 |
| --- | --- | --- |
| `tool-fs` | `read`、`readImage` 为布尔值，`readLimit` 为正整数行数 | 文本关闭，图片开启，行数沿用 DSH 默认值 |
| `route-policy` | `normal`、`low`，可选 `vision-model`、`vision-alt`、`text-model` | 两档预算均使用 `vision-model` |

### 快照生命周期

- `Snapshot(version, plugins)` 保存整数版本号和嵌套配置字典。`initial_graph()` 创建 v1，`proposal()` 返回上面的示例操作。
- `preview(base, ops)` 深拷贝配置，按顺序校验并应用补丁，返回版本号加一的候选。父快照保持原样。
- `smoke_record(ops)` 将父快照、操作和候选封装为预览记录。候选的版本号只表示拟议版本。

`Snapshot` 本身可变。调用方和自定义探针应将传入的快照视为只读，避免改变重试基准。同轮的多个候选都使用 `base.version + 1`，查找某次候选时还需看 `attempt`。

## 3. F1 如何决定是否接受

[round.py](round.py) 的 `run_round(base, ops, run_dir, *, probe=observe)` 是主入口。它返回最终接受的 `Snapshot`，拒绝时返回原父快照。Python 调用方可把返回值作为下一轮的 `base`。

下面从已有运行恢复最终版本，再提交一项配置修改。读取 `final_version` 可兼容上一轮被拒绝的情况。只从可信的本地记录恢复，`Snapshot(**data)` 不会校验配置。

```python
import json
from pathlib import Path
from pgm.graph import Snapshot
from pgm.round import run_round

previous = Path("artifacts/runs/round")
summary = json.loads((previous / "summary.json").read_text(encoding="utf-8"))
path = previous / "snapshots" / f"v{summary['final_version']}.json"
base = Snapshot(**json.loads(path.read_text(encoding="utf-8")))
ops = [{"op": "patch", "plugin_id": "route-policy", "config_patch": {"low": "vision-alt"}}]
accepted = run_round(base, ops, Path("artifacts/runs/round-next"))
```

### 3.1 查找功能退化

[host.py](host.py) 用 `Request(tool, budget, attachments)` 描述请求。`DOMAIN` 共 8 种组合，覆盖两种工具（`read`、`read_image`）、两档预算（`normal`、`low`）和附件存储的有无。

[verify.py](verify.py) 的 `compile_reach()` 根据工具开关、附件服务和模型输入能力生成 Z3 条件。文本读取只依赖开关，图片读取还要求附件服务可用且当前模型支持图片。

`difference()` 寻找同一条件下父版本能正常返回、候选会失败的工具。找到时返回具体请求 `witness`，再删去不影响损失成立的条件，得到 `cube`。两者分别用于回放和解释。

- `ENTRIES` 将请求工具名映射到配置开关、附件要求和输入模态。注意工具名 `read_image` 对应开关 `readImage`。`CAPABILITIES` 声明各模型的输入模态。
- 对父版本中启用的每个工具，`_sat()` 求解 `父版本调用成功 ∧ ¬候选调用成功`。候选缺少该工具时按调用失败处理。每次求解限时 2 秒，求解器返回未知时抛出 `Unknown`。
- `difference()` 只返回首个损失的 `(Request, cube)`，无损失返回 `None`。例如关闭图片工具时，若原有两档路由都支持图片，解释只需保留 `attachments=true`，预算可省略。

### 3.2 用 DSH 核对预测

1. [host.py](host.py) 的 `observe()` 将配置与请求批量传给 Node.js 子进程。每轮只测一次父版本，每次尝试都重新测候选。
2. [dsh.ts](dsh.ts) 的 `observe()` 为每个请求创建独立目录和 Cordis 上下文，调用真实 DSH 文件工具。`Catalog` 提供受控的模型能力信息，禁用推理。
3. [verify.py](verify.py) 的 `checked()` 核对请求、路由、工具注册和返回状态。缺失观测、预测冲突、未识别错误或超时会使本轮进入 `UNKNOWN`，保留父版本。

**能返回与内容正确分开判断。** `outcome=returned` 表示调用成功。`correct` 记录文本是否匹配，或图片的 PNG 类型和存储字节是否与输入一致。

#### Python 与 Node.js 的接口

`probe(snapshot, requests) -> list[dict]` 接收快照和有序的 `tuple[Request, ...]`。默认实现把每个请求连同 `plugins` 组成 JSON 数组写入子进程标准输入，整批限时 30 秒。标准输出只能包含结果数组，调试日志写入标准错误。

返回值必须与请求逐项同序。每行包含 `tool`、`budget`、`attachments`、`model`、`registered`（工具名列表）和 `outcome`。已注册的图片请求还要返回实际解析的模型 `resolved`。

| `outcome` | `checked()` 接受的条件 | 解释 |
| --- | --- | --- |
| `missing` | 请求的工具未注册，且与开关和附件条件一致 | 工具未提供 |
| `error` | 已注册的图片工具返回 `MODEL_DOES_NOT_SUPPORT_IMAGES` | 当前模型拒绝图片输入 |
| `returned` | 工具已注册且 `correct` 为布尔值 | 调用成功，内容正确性另计 |

`checked()` 还会用 `_holds()` 代入当前请求的环境变量，逐项比较预测与观测，返回以冻结的 `Request` 为键的字典。自定义 `probe` 也要支持只含一个反例请求的批次。内容校验由探针负责，Python 端不会重新比对文件。

### 3.3 回放修复与收益判断

- **发现损失**时，`_cause()` 按操作数从少到多枚举保序子集，在同一请求上比较失败状态和错误码。移除首个能复现失败的最短子集，再从原父快照验证剩余操作。没有剩余操作或已达三次尝试上限时拒绝。
- **结构通过**后，使用 `_score()` 的结果计算收益。`VALIDATION` 只含正常预算且有附件存储的两个请求，每项正确记 1 分，否则记 0 分。`gain` 等于候选平均分减去父版本平均分。只有 `PASS` 且 `gain > 0` 才提交。

`_cause()` 复用完整提案已有的失败观测。若只有完整提案能复现失败，就移除全部操作并拒绝。多个同样短的子集都能复现时采用枚举顺序中的第一个，因此定位结果不代表唯一原因。

### 3.4 跟踪默认提案

| 尝试 | 候选修改 | 观测与决策 |
| --- | --- | --- |
| 1 | 开启文本读取，低预算改用纯文本模型 | 正常预算两项均正确，但低预算且有附件时图片读取失败。单独回放第 2 项复现错误，记录 `cause_indices=[1]`，进入 `repair` |
| 2 | 从 v1 仅开启文本读取 | 原图片能力保留，计分请求从 1/2 正确变为 2/2，`gain=0.5`，提交 v2 |

该例共请求 26 次观测，分别为父版本 8 次、两个候选各 8 次、两个单操作回放各 1 次。数值来自这个示例的运行记录，其他提案的请求数和收益由实际执行决定。

## 4. 如何读运行结果

先看 `summary.json` 的 `decision` 和 `final_version`，再按需追查 `ledger.jsonl`。进程退出码 0 也可能表示正常拒绝。

| 文件 | 关注内容 |
| --- | --- |
| `summary.json` | 最后一次尝试的状态、决策、原因、收益，以及整轮尝试次数、请求数和耗时 |
| `ledger.jsonl` | 每行一次尝试。查看 `ops`、观测、前后得分。发生损失时，用 `witness`、`cube`、`trials` 和从 0 开始的 `cause_indices` 还原修复过程 |
| `snapshots/v*.json` | 始终保留父版本，只有提交成功才另存新版本 |

### 状态与排错

| `status` | `decision` | 优先检查 |
| --- | --- | --- |
| `PASS` | `commit` 或 `reject` | 查 `reason` 是 `positive_gain` 还是 `no_gain`。对照 `before`、`after` 与计分请求的 `correct` |
| `LOSS` | `repair` 或 `reject` | 用 `witness` 在父版本与候选中找同一请求，再对照 `trials`。索引指向当前行的 `ops` |
| `INVALID` | `reject` | 查提案文件、JSON 顶层键、操作目标和字段类型。校验失败发生在调用探针之前 |
| `UNKNOWN` | `reject` | 先读 `reason`。探针缺失时重新构建，附件写入失败时检查硬链接权限，预测冲突时对照注册表、模型解析和 `ENTRIES` |

F1 正常结束时，`INVALID`、`UNKNOWN` 返回退出码 2，其他状态返回 0。若没有生成摘要，先检查进程异常和输出目录。F0 非法输入只打印错误并返回 2。

**解析日志时注意**　`parent_observations` 仅在首次测量父版本时记录。`before` 和 `after` 在观测核对成功后写入，只有 `PASS` 才计算 `gain`，摘要中的 `null` 不能当作 0。`requested_observations` 统计发起的请求数，包含回放和失败批次。

## 5. 测试与维护

```sh
python -m pytest -q tests/pgm/test_f0.py
python -m pytest -q tests/pgm/test_f1.py
```

- [test_f0.py](../tests/pgm/test_f0.py) 检查预览回放、非法输入和父版本不变性。
- [test_f1.py](../tests/pgm/test_f1.py) 覆盖真实 DSH 调用、跨轮保护、操作换序、无收益拒绝和异常观测。运行前需完成 F1 构建。

### 按改动范围检查

| 改动 | 需要同步检查 | 建议覆盖的回归场景 |
| --- | --- | --- |
| 提案格式或可编辑节点 | `run`、`preview`、`_cause` 对子集可执行性的假设 | 预览可回放，非法操作不改变父版本，交换操作顺序仍能定位 |
| 工具或模型 | `graph.py` 允许值、`DOMAIN`、`ENTRIES`、`CAPABILITIES`、`Catalog` 与 DSH 注册逻辑 | 开关关闭、缺附件、模型模态不匹配和正常返回 |
| 环境维度 | `Request`、`DOMAIN`、TypeScript 请求类型、Z3 变量、`_values` 和 `difference` 的反例构造 | 反例可实际回放，解释可去掉无关条件 |
| 计分或准入 | `VALIDATION`、`_score`、`run_round` 和日志字段 | 有损失但分数提高、调用成功但内容错误、平分拒绝 |

F1 的 `_score()` 只适用于两个固定样例。多题评测通过 `run_round(..., evaluator=...)` 按实例 ID 计分。[test_f2_1.py](../tests/pgm/test_f2_1.py) 覆盖多题对齐、真实读取截断、补丁隔离、多故障回放和异常拒绝。普通 pytest 不会拉取镜像或代替官方评测。

## 6. F2.1 · SWE-bench Verified

### 6.1 两种修改分别保存

- **插件修改**在 [verified.json](verified.json) 的 `ops` 中，决定 DSH 能提供哪些源文件和内容。最终提交的是插件快照。
- **解题补丁**由 Agent 针对每个仓库编写。官方 harness 在对应容器内应用补丁并运行测试。这些补丁只保存在运行目录，不写入 PGM 代码。

### 6.2 准备与执行

先完成第 1 节的 DSH 构建。在控制端安装 `python -m pip install -e ".[swe,dev]"`。在运行 Docker 的 Linux 环境用独立 Python 安装 `swebench==5.0.2`。下载 [Verified 官方测试表](https://huggingface.co/datasets/SWE-bench/SWE-bench_Verified/tree/main/data) 到 `artifacts/data/verified.parquet`，需包含 `image` 和 `eval_script`。仅使用可信的官方数据，评测脚本会在容器中执行。

以下为同机 Linux 示例。在 Windows 上调用 WSL 时，两条命令均追加 `--wsl Ubuntu-24.04 --python <WSL中评测环境的Python绝对路径>`。

```sh
python -m pgm.swe stage --dataset artifacts/data/verified.parquet --plan pgm/verified.json --workspace .tmp/verified-work
# 根据每个目录的 issue.json 编辑 repo/，完成后在 issue.json 旁创建 ready 文件
python -m pgm.swe run --dataset artifacts/data/verified.parquet --plan pgm/verified.json --workspace .tmp/verified-work --run-dir artifacts/runs/verified
```

1. `stage` 枚举父版本及允许的补丁子集。`read_source` 从断网容器的指定基础提交读取所选文件，`view` 通过 DSH 取得文本。此时不加载参考补丁、隐藏测试或判分结果。
2. 每个 `<instance_id>/<摘要>/` 保存题面、读取证据和可编辑的 `repo/` 源码子集。摘要取决于题面、基础提交、实例号与实际可见内容。相同输入复用同一份解答，重复执行不会覆盖已有编辑。要独立解题请换工作目录。
3. Agent 只编辑提供的文件。无源码或决定放弃时可明确提交空补丁。没有 `ready` 时按证据缺失处理。目录隔离依赖调用方遵守访问范围，未实现针对恶意解题者的权限隔离。
4. `run` 复测 DSH，`collect` 从匹配的目录生成统一差异。每个版本在独立目录执行 `grade`，使用新的运行 ID 调用官方 harness。`scores` 校验报告覆盖范围，任何缺题、环境故障或不明确失败都会阻止提交。

### 6.3 如何复核

查看 `parent/` 和各 `attempt-N/` 的 `evidence.json`、`predictions.json`、`harness.log`、`pgm.*.json` 及 `logs/`。判分输入包含隐藏测试信息，不能回传给解题者。每个 `resolved_id` 得 1 分，未解决和明确空补丁得 0 分。以固定题数为分母计算解决率差。

账本的 `changes` 按新增解决、退化、保持成功、仍未解决分别记录 `gained/lost/kept/unsolved`。`parent_audit` 和 `audit` 保留工具调用的预测与观测。即使两题均通过，原有调用出现退化仍需修订。`requested_observations` 只统计结构检查与回放请求，不包含解题读文件和 Docker 测试。

这份计划只选取 Flask 和 Requests 各一题。低预算图片调用是独立的 DSH 检查，未包含在两题的官方评分中。固定路径、关闭文本读取的父版本和共享解答都限制了结论范围，不能据此估计完整基准的解决率或自主改进收益。

## 7. F2.1+ · 自动解题

### 7.1 启动

沿用第 6 节的官方测试表、Docker 和 Linux harness。控制端安装 `python -m pip install -e ".[agent,dev]"`，运行 `python -m pgm.prepare` 构建两个 Node 入口。已有依赖时可用 `python -c "from pgm.prepare import bundle; bundle()"` 仅重建。根目录 `.env` 需要 `MODEL_API_KEY`、`MODEL=deepseek-flash`、`BASE_URL=https://api.deepseek.com`。

以下命令会把公开题面、提示词与工具输出发给 DeepSeek 并产生费用。Windows 端按第 6 节追加 WSL 参数。每次运行使用新目录。

```sh
python -m pgm.agent --dataset artifacts/data/verified.parquet --run-dir artifacts/runs/agent-base --ids pallets__flask-5014 psf__requests-1142
python -m pgm.agent --dataset artifacts/data/verified.parquet --run-dir artifacts/runs/agent-pair --proposal pgm/compact.json --ids django__django-10097 psf__requests-1724 pytest-dev__pytest-10051
```

第一条只运行正常基线。第二条通过 `run_round` 对相同实例分别运行父版本和候选，每题独立解题、独立判分。结构检查通过且解决率严格提高才接受新配置。若出现 `UNKNOWN`，先看账本和各目录下的 `harness.log`。

若基线的官方结果仍有歧义，配对流程会停止。可在新目录为第二条命令追加 `--candidate-only` 独立评测相同候选，保留原决策。此模式不写入获准快照。请保留官方的 `ambiguous_failure_ids` 及原始日志，勿将空缺分差解释为 0。

### 7.2 执行路径

1. `repository` 从官方镜像按 `base_commit` 导出 Git 归档，核对提交号，在新容器的内存盘解包并建立干净 Git 基线。不向解题容器挂载宿主文件、仓库历史或评测答案。它断网运行，最多 2 核、3 GiB 内存。
2. `solve` 仅把题面和工具定义交给 DSH。Node 端通过测试辅助库装配原生 AgentLoop 和工具注册表。`Bridge` 通过标准输入输出转发模型请求和工具调用。控制端负责调用 API、执行 Docker 命令和记录轨迹。
3. 每步输出一个 JSON 动作，选择 `search`、`read`、`edit`、`shell` 或 `finish`。Agent 自行查找文件、编辑、执行测试。每题最多 14 次模型请求，单次命令限 35 秒。步数耗尽时保留现有修改；调用异常或预算不足则停止。
4. `evaluate` 用 Git 收集工作区差异，交给 `swe.grade` 在独立的官方容器判分。解题期间只能看到原仓库自带测试，官方评测脚本和结果不会进入模型上下文。

### 7.3 可修改项与边界

| 节点 | 正常基线 | [紧凑配置](compact.json) |
| --- | --- | --- |
| `tool-fs` | 开启读取，每次 120 行 | 60 行 |
| `search` | 最多 40 条结果 | 20 条 |
| `context` | 单次工具反馈最多 5,000 字符 | 2,500 字符 |
| `guidance` | 提示做针对性检查 | 不变 |

修改 `coding_graph()` 时核对 `preview` 允许的字段及 `repo.execute` 和 `messages` 的实际行为。模型、预算、图片路由和官方判分器固定。工具由本项目注册到 DSH，实际在容器中执行。`shell` 也可用来读文件或搜索，因此行数和条数属于专用工具参数，不构成权限边界。原有 8 条结构检查仍覆盖文件与图片工具，不能证明搜索质量、上下文完整性或代码语义正确。

### 7.4 预算与复核

所有输出目录共用 `artifacts/runs/pgm-f21plus/budget.sqlite`，上限 5 元。请求前按消息字节数、协议余量和最大 1,536 输出 token 预留，响应后按 [DeepSeek 官方高峰价](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/) 与返回的缓存命中数结算。未获得用量的请求保留预留额。账本单位为百万分之一元，统计值是保守估算。价格变化时先复核费率。

每组的 `graph.json` 保存配置，`<实例>.jsonl` 保存实际调用、结果、步数、耗时与费用，`<实例>.diff` 保存补丁。结合官方逐题报告复核 `scores.json` 或配对运行的 `ledger.jsonl`。离线测试见 [test_agent.py](../tests/pgm/test_agent.py)，不访问付费 API。

### 7.5 复核判分歧义

官方汇总标记 `no_tests_collected` 时，[swe.py](swe.py) 的 `reviewed_scores` 只复核已完成且判为未解决的实例。要求补丁应用成功、无环境错误、测试退出码为 1，且官方指定的 `FAIL_TO_PASS` 和 `PASS_TO_PASS` 全部出现在测试输出区间。当前支持明确的 `PASSED/FAILED 测试名` 行。每项须有唯一结果，并与逐题报告一致。其他格式、缺项、冲突或其他警告均保留 `UNKNOWN`。复核只确认执行证据，不改变官方解题结论。

对已中止的单次对照和另存的独立候选，可执行以下离线命令。它核对配置、题目和补丁，复用原始观测，重新运行准入逻辑，写入全新目录。不会调用模型或重新执行 Docker 测试。

```sh
python -m pgm.recheck artifacts/runs/pgm-f21plus/paired artifacts/runs/pgm-f21plus/compact artifacts/runs/pgm-f21plus/reviewed
```

检查新目录的 `summary.json`、`ledger.jsonl` 及每侧的 `source.json` 和 `review.json`。原始官方报告与首次裁决保持不变。

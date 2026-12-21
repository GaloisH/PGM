# PluginCoEvo

## 当前开发入口

| 目录 | 用途 |
| --- | --- |
| [pgm/](pgm/README.md) | 当前 DSH 插件图实现，负责快照、验证、回放和 SWE-bench 解题 |
| [tests/pgm/](tests/pgm/) | PGM 测试 |

发行包 `plugincoevo` 只安装 `pgm`。

从仓库根目录执行以下命令可生成离线预览，使用 Python 3.11+，请指定空目录。

```bash
python -m pgm --smoke --run-dir artifacts/runs/preview
```

验证、解题和依赖准备见 [PGM 指南](pgm/README.md)。

## 本地资料

研究文档和实验记录位于 `docs/`，依赖内部资料的研究脚本位于 `experiments/`。本地资料与运行产物不随 Git 分发。

| 目录 | 用途 |
| --- | --- |
| artifacts/archive/ | 源码快照与历史备份 |
| artifacts/data/ | 数据集 |
| artifacts/runs/ | 运行记录、快照和费用账本 |
| artifacts/output/ | 报告、图表与回归材料 |

迁移已有工作区时，请将原 `runs/` 整体移入 `artifacts/`，保留 `pgm-f21plus/budget.sqlite` 的累计费用。

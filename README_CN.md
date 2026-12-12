# ASSIGN 统一科研工作台

从研究首页建立或恢复研究，导入 CSV、SMILES 或 SDF。选择严格小于的 Vina 阈值，查看 RDKit 化学身份、描述符和异常记录，再保存母体选择。研究内支持确定性分子编辑、可选本地 PLIP 与 ADMET，以及双语报告下载。

靶标反查支持本地生成三维查询 SDF、下载查询清单和登记外部回传。研究人员自行操作外部网站。回传候选靶点保留原始顺序和证据状态。阅读时请区分本地计算、历史回放与模拟示例。

本开发分支使用单一 Web 入口、FastAPI 和独立 PostgreSQL。首次使用可从三行合成数据 `examples/screening_demo.csv` 开始。[安装](docs/M1_RUNTIME.md) · [示例流程](docs/CPU_QUICKSTART.md) · [运行边界](docs/UNIFIED_WORKSPACE.md) · [验证状态](docs/CURRENT_STATUS.md)

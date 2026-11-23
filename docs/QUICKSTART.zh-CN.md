> Historical upstream documentation. This partial source archive is not a runnable release. See the repository README and docs/CURRENT_STATUS.md.

# Windows 本地审阅版

先准备自己的空 PostgreSQL 库、Node 和带 RDKit 的 Python 环境。按英文安装页创建虚拟环境、安装锁定依赖。用 `scripts/preview.ps1` 的 Migrate、Build、Api、Web 启动。浏览器地址为 http://127.0.0.1:19770/。数据库密码由本机凭据机制提供。

在研究工作区创建研究，再导入 DrugCLIP 表、SMILES 或 SDF。候选列表按分子展示；预测与残基详情按靶点、构建体和 Seed 展开。切换语言后可继续查看同一研究。新研究没有真实计算时，页面会说明缺少的证据。教学示例、模拟 Worker 和正式合格的预测分别标注。

人工、推荐、混合优选均基于当时的证据快照。确认目标和名单后建立多母体 Portfolio。生成、化学与立体 QC、登记、性质、D2 评价与目标达成分别记录。真实资源许可、上传范围与模型预算由安装者自行签收。普通 CPU 审阅无需配置 API Key。

在 Windows 上初始化新 PostgreSQL 时，把数据目录放在当前用户可写的短英文路径，例如 `C:\lab\assign-pg`。此次独立安装遇到过中文数据目录造成的编码错误；用短英文路径成功完成初始化。恢复源码时先校验文件，再连接自己的数据库和科学环境。

本候选不含原研究数据库、论文原始材料或生产凭据。正式发表、公开许可及第三方真实新靶点复现尚需独立签收。


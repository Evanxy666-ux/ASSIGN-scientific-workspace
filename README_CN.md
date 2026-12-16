# ASSIGN 统一科研工作台

**ASSIGN: Agent-aSsisted, Structure-Informed and reference-Guided computational screeNing of small molecules**

## Showcase · 概念片头与全流程介绍视频

从分子筛选到研究报告，跟随 P2Y14R 案例了解 ASSIGN 的六步工作流。

英文审稿版以 [9J0I](https://www.rcsb.org/structure/9J0I) 和 [EMD-61055](https://www.ebi.ac.uk/emdb/EMD-61055) 为实验参照，分别展示五个预测构象与芳环 C–H 到 N 的改构。磷脂层和配体移入镜头仅示意空间方位，不能用来推断结合路径。

[![查看 ASSIGN 英式讲解版影片、字幕与音轨](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/ASSIGN_v0.8.2_Poster_1080p.png)](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/tag/v0.8.2-structure-grounded-english-reviewer-showcase)

| 影片 | 1080p60 视频 | 48 kHz 立体声母带 |
|---|---|---|
| 全流程介绍 · 75 秒 | [MP4](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/ASSIGN_v0.8.2_Showcase_Full_1080p60.mp4) | [M4A](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/ASSIGN_v0.8.2_Showcase_Full_48k.m4a) |
| 概念片头 · 15 秒 | [MP4](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/ASSIGN_v0.8.2_Intro_15s_1080p60.mp4) | [M4A](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/ASSIGN_v0.8.2_Intro_15s_48k.m4a) |

75 秒全片默认使用英式英语讲解，前 15 秒只有音乐。可在播放器切换至纯配乐或开启英文、中文字幕。网页剧场还支持中英同显。

[纯享配乐 · 48 kHz](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/ASSIGN_v0.8.2_Showcase_BGM_48k.m4a) · [英文字幕](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/ASSIGN_v0.8.2_Showcase_Subtitles_EN.vtt) · [中文字幕](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/ASSIGN_v0.8.2_Showcase_Subtitles_ZH.vtt)

[GitHub Release](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/tag/v0.8.2-structure-grounded-english-reviewer-showcase) · [showcase_manifest.json](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/showcase_manifest.json)

Boltz-2 的亲和力指标（Predicted IC50-like）与三维结合构象均为计算预测。提名分子是待实验验证的计算探针。靶点反钓使用 WORKFLOW_FIXTURE 演示数据，只提供待验证线索。

## 快速开始

从研究首页建立或恢复研究，导入 CSV、SMILES 或 SDF。选择严格小于的 Vina 阈值，查看 RDKit 化学身份、描述符和异常记录，再保存母体选择。研究内支持确定性分子编辑、可选本地 PLIP 与 ADMET，以及双语报告下载。

靶标反查支持本地生成三维查询 SDF、下载查询清单和登记外部回传。研究人员自行操作外部网站。回传候选靶点保留原始顺序和证据状态。阅读时请区分本地计算、历史回放与模拟示例。

本开发分支使用单一 Web 入口、FastAPI 和独立 PostgreSQL。首次使用可从三行合成数据 `examples/screening_demo.csv` 开始。[安装](docs/M1_RUNTIME.md) · [示例流程](docs/CPU_QUICKSTART.md) · [运行边界](docs/UNIFIED_WORKSPACE.md) · [验证状态](docs/CURRENT_STATUS.md)

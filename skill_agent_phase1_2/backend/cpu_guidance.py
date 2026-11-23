"""Versioned, read-only local help. Matches application-defined codes, never user text."""
import hashlib
from typing import Literal

from fastapi import APIRouter

REVISION = "m1.cpu-guidance.1"

# component, exact exception or row codes, bilingual symptom and next action.
PLAYBOOKS = (
    ("source", ("CSV_INVALID_HEADERS","COLUMN_MAPPING_REQUIRED","COLUMN_MAPPING_CONFLICT"),
     ("列映射需要调整", "Check column mapping"),
     ("查看源文件表头，选择互不重复的分子编号、SMILES 及所需分数字段，然后重新预览。", "Review the file headers, map distinct ID, SMILES and score columns, then preview again.")),
    ("source", ("INPUT_ENCODING_OR_FORMAT","INVALID_BASE64","INPUT_ROW_LIMIT","SOURCE_SIZE_LIMIT","SDF_RECORD_BOUNDARIES_INVALID","SDF_SIZE_LIMIT"),
     ("文件格式或大小不符合要求", "Input format or size is unsupported"),
     ("核对 CSV 编码、文件大小和记录数。每条 SDF 记录须以 $$$$ 行结束。保留原件并从网页重新导入修正副本。", "Check CSV encoding, file size and record count. End each SD record with a $$$$ line. Keep the original and import a corrected copy.")),
    ("chemistry", ("UNDEFINED_STEREO","STRUCTURE_REPRESENTATION_REQUIRES_REVIEW","SOURCE_ATOM_MAP_REQUIRES_REVIEW"),
     ("分子结构需要核对", "Review the molecular structure"),
     ("查看异常行及原始化学来源。有依据时补充结构后重新导入，其余合格身份可继续使用。", "Inspect the flagged row and its source. Import a corrected structure only when supported by evidence. Other qualified identities remain usable.")),
    ("chemistry", ("LOCAL_RDKIT_ENVIRONMENT_REQUIRED","RDKIT_ENVIRONMENT_VERSION_DRIFT","CPU_CHEMISTRY_UNAVAILABLE","RDKIT_IMPORT_FAILED"),
     ("化学环境不可用", "Chemistry environment unavailable"),
     ("在工具状态页核对本地化学环境。由安装者依据 CPU Quickstart 修复锁定版本后，再重试化学步骤。", "Check the chemistry tool status. Have the installer repair the pinned environment using CPU Quickstart, then retry the chemistry step.")),
    ("study", ("RESEARCH_RECORD_NOT_FOUND","IDENTITY_NOT_IN_VERSION","REPORT_NOT_IN_RESEARCH","SELECT_PARENT_BEFORE_EDIT"),
     ("研究或筛选版本不匹配", "Study or screening selection differs"),
     ("重新打开原研究，选择保存的筛选版本与合格分子。编辑衍生物前先保存母体选择。", "Reopen the original study and select its saved screening version and qualified candidate. Save the parent selection before editing.")),
    ("storage", ("ARTIFACT_MISSING","ARTIFACT_HASH_MISMATCH","ARTIFACT_INDIRECT_PATH","REPORT_SNAPSHOT_HASH_DRIFT"),
     ("文件或校验值不一致", "Artifact or checksum mismatch"),
     ("保留现有记录，暂停使用该输出。请实例维护者核对该实例的原始只读备份与 SHA-256，然后重新打开下载。", "Retain the current record and withhold this output. Ask the instance maintainer to verify its original backup and SHA-256 before trying the download again.")),
    ("reports", ("CONFIGURE_CJK_REPORT_FONT",),
     ("中文 PDF 字体不可用", "Chinese PDF font unavailable"),
     ("请安装者在本地报告环境中指定有权使用的中文字体，然后从原研究页面重新生成报告。", "Have the installer configure a licensed local Chinese font for reports, then regenerate the report from the original study.")),
    ("database", ("LOCAL_DATABASE_UNAVAILABLE","SCHEMA_MIGRATION_REQUIRED"),
     ("研究数据库暂不可用", "Study database unavailable"),
     ("由安装者核对本地数据库连接及已安装版本的迁移状态，再从网页重新打开已有研究。", "Have the installer check the local database connection and migrations for this version, then reopen the existing study.")),
    ("workflow", ("IDEMPOTENCY_BODY_CONFLICT","IDEMPOTENCY_KEY_REQUIRED"),
     ("操作请求需要重新核对", "Reconcile this operation"),
     ("刷新并查看已有结果。若仍需执行更改，使用页面中的明确操作提交一次。", "Refresh and inspect saved results. If the change is still needed, submit it once with the visible page control.")),
    ("structure", ("PLIP_RUNTIME_NOT_CONFIGURED","PLIP_RUNTIME_FAILED_OR_TIMED_OUT","PLIP_RUNTIME_FAILED"),
     ("PLIP 环境需要检查", "Check the PLIP environment"),
     ("查看可选科学工具配置及运行状态。请安装者验证本机独立 PLIP 环境，原始输入可继续保留。", "Inspect optional tool configuration and status. Have the installer verify the isolated local PLIP runtime and retain the original inputs.")),
    ("structure", ("PLIP_LIGAND_STEREO_OR_IDENTITY","PLIP_POSE_STEREOCHEMISTRY_MISMATCH","PLIP_COORDINATE_MAPPING_AMBIGUOUS","PLIP_XML_RESIDUE_MAPPING_FAILED","PLIP_NO_COMPARABLE_COVERAGE","PLIP_INCOMPLETE_OR_NONSTANDARD_RESIDUE","PLIP_PROTEIN_ELEMENT_MISMATCH"),
     ("配体、坐标或比较范围不匹配", "Ligand, coordinates or comparison coverage differ"),
     ("核对结构与同一姿势下的 SDF、身份、链及 canonical 编号。只比较具有共同且已验证覆盖的记录。", "Check the structure and same-pose SD file, identity, chains and canonical numbering. Compare only verified common coverage.")),
    ("admet", ("ADMET_IDENTITY_OUTSIDE_SCREENING","ADMET_SELECTED_IDENTITY_MISSING","ADMET_ENDPOINT_UNIT_OR_TYPE_MISMATCH","ADMET_WEIGHTS_METADATA_INVALID","ADMET_MODEL_METADATA_MISMATCH"),
     ("已有 ADMET 文件无法与本轮证据绑定", "Existing ADMET result does not match"),
     ("核对原结果的分子、当前筛选版本、模型版本、权重记录和端点单位，使用对应的原始结果文件。", "Check the study identities, screening version, model version, weight record and endpoint units. Select the matching original export.")),
    ("edit", ("RULE_OR_SITE_NOT_APPLICABLE","STEREOCHEMISTRY_CHANGED","PARENT_IDENTITY_DRIFT"),
     ("编辑不符合当前母体的化学条件", "Edit does not qualify for this parent"),
     ("重新打开已选母体及其可用编辑位点。保留未通过的原因，只对有资格的位点继续。", "Reopen the selected parent and its eligible edit sites. Retain the failure reason and continue only with qualified edits.")),
)

INDEX = {code: (component, title, action) for component, codes, title, action in PLAYBOOKS for code in codes}


def lookup(code: str, lang: Literal["zh", "en"] = "zh") -> dict:
    index = 1 if lang == "en" else 0
    base = {"revision": REVISION, "matched": False, "recovery": "GUIDANCE_ONLY"}
    match = INDEX.get(code) if isinstance(code, str) and len(code) <= 96 else None
    if match is None:
        return {**base, "fingerprint": None, "component": None,
                "title": ("暂未匹配本地故障知识", "No matching local guidance")[index],
                "action": ("保留当前记录，查看最近操作和对应研究状态。", "Retain the record and inspect the latest operation and study status.")[index]}
    component, title, action = match
    fingerprint = hashlib.sha256((REVISION + "/" + code).encode()).hexdigest()[:16]
    return {**base, "matched": True, "fingerprint": fingerprint, "component": component,
            "title": title[index], "action": action[index]}


def router():
    api = APIRouter(prefix="/api/v1/cpu/guidance")

    @api.get("/{code}")
    def read(code: str, lang: Literal["zh", "en"] = "zh"):
        return lookup(code, lang)
    return api

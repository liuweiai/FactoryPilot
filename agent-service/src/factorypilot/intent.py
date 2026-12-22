"""Deterministic upper bounds on a run's scope, reads and side effects."""
from __future__ import annotations

import re
import unicodedata

COLLECTORS = ("mes_data", "alarm_data", "maintenance_data", "knowledge_data")
NUMBER = r"(?:[0-9]+|[零〇一二两三四五六七八九十]+)"
_NUMS = {char: i for i, char in enumerate("零一二三四五六七八九")}
_NUMS.update({"〇": 0, "两": 2})


def normalize(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).upper()


def _line(number: str) -> str:
    if number.isascii():
        return f"LINE-{int(number):02d}"
    if "十" in number:
        tens, _, units = number.partition("十")
        if len(tens) > 1 or len(units) > 1 or "十" in units:
            return "UNKNOWN"
        return f"LINE-{_NUMS.get(tens, 1) * 10 + _NUMS.get(units, 0):02d}"
    return f"LINE-{int(''.join(str(_NUMS[d]) for d in number)):02d}"


def check_scope(query: str, line_id: str, device_id: str) -> dict | None:
    text = normalize(query)
    # Keep a word boundary in "LINE-02 SOP" and "DEV-L02-LASER OPT-207".
    # Removing whitespace indiscriminately would create an unrelated identifier.
    ids = unicodedata.normalize("NFKC", query).upper()
    ids = re.sub(r"\s*([-_])\s*", r"\1", ids)
    ids = re.sub(r"LINE\s+(?=[0-9])", "LINE", ids)
    lines = {_line(n) for n in re.findall(r"LINE[-_]?([0-9]+)", ids)}
    for group in re.findall(rf"((?:{NUMBER}[、,与和及])+{NUMBER})号(?:生产|产)?线", text):
        lines.update(_line(n) for n in re.findall(NUMBER, group))
    lines.update(_line(n) for n in re.findall(rf"({NUMBER})(?:号(?:生产|产)?线|产线|生产线)", text))
    lines.update(_line(n) for n in re.findall(
        rf"(?<!号)(?:产线|生产线)(?:编号)?[:#-]?({NUMBER})(?![0-9.%:时分批天])", text
    ))
    devices = set(re.findall(r"DEV-L[0-9]+-[A-Z0-9_-]+", ids))
    multiple = len(lines) > 1 or len(devices) > 1 or bool(re.search(
        rf"多(?:个|条|台)?(?:设备|产线)|[两二三四五六七八九十2-9](?:台|条产线)|全部产线|全线设备|"
        rf"{NUMBER}(?:号)?[、,与和及至~/-]{NUMBER}号(?:产)?线", text
    ))
    malformed = bool(re.search(r"LINE[-_](?![0-9])|LINE[-_]?[0-9]+[A-Z_]|DEV-L(?![0-9]{2}-[A-Z0-9])|DEV\s+L[0-9]", ids))
    if multiple or malformed or (lines and lines != {line_id}) or (devices and devices != {device_id}):
        # A parent never runs tools. Only explicit, unambiguous line IDs or
        # known one-laser-per-line device IDs can become read-only children.
        identifiers = {f"LINE-{d[5:7]}" for d in devices if re.fullmatch(r"DEV-L[0-9]{2}-LASER", d)}
        resolved = lines or identifiers
        supported = {f"LINE-{number:02d}" for number in range(1, 11)}
        can_split = (
            not malformed and len(identifiers) == len(devices) and 2 <= len(resolved) <= 10
            and resolved <= supported and (not devices or not lines or lines == identifiers)
        )
        options = []
        if can_split:
            topic = "良率与批次异常" if re.search(r"良率|质量|合格率|不良|批次|漏码|模糊", text) else "设备告警与维修记录"
            options = [{"line_id": line, "query": f"{line} 只读分析{topic}，请核对本线设备和近期证据。"}
                       for line in sorted(resolved)]
        return {
            "split_options": options,
            "status": "scope_requires_split", "reasons": ["multiple_or_mismatched_scope"],
            "requested_line": line_id, "detected_lines": sorted(lines), "detected_devices": sorted(devices),
            "next_steps": (["可分别创建只读诊断，每条产线独立取证，不沿用审批。"] if options
                           else ["每个任务只选一条产线和一台设备。核对问题中的编号与表单后重新提交。"]),
        }
    return None


_READ_ONLY = re.compile(
    r"只(?:需要|想|需|做|用|要|允许|能)?(?:读|看|查|分析|诊断|排查|解释|了解|给出?原因|提供建议)|"
    r"仅(?:需|做|限|作|查询|分析|诊断|排查|供参考)|"
    r"(?:不(?!良|合格)(?:要|得|可|必|能|用|需|允许|希望|想|准)?|禁止|无需|勿|别|拒绝|暂缓|避免|严禁|先不)"
    r".{0,14}(?:工单|提单|派单|建单|开单|下单|写|执行|更改|改动|修改|调整|变更|处置|操作|审批|抽检|处理)|"
    r"READ[-_]?ONLY|DONOT(?:WRITE|CREATE|CHANGE|EXECUTE)|NO(?:WRITES?|ACTIONS?)"
)
_DIAGNOSIS = re.compile(r"原因|根因|为何|为什么|分析|排查|诊断|怎么回事|调查|解释|判断")
_PROPOSAL = re.compile(r"处置|方案|处理|工单|派单|建单|开单|给出建议|采取措施|执行|维修建议|解决|整改")
_INCIDENT = re.compile(r"降|跌|异常|衰减|走低|波动|过低|不良|模糊|偏移|缺陷|漏码|低于|故障|中断|报警|超限|停线|告警|OPT-207")
_LOOKUP = re.compile(r"查|看|列出|提供|获取|统计|有[哪些多少]|最近|上月|上个|本月|清单|是多少|有什么|记录|历史|明细|报告|手册|SOP|规范|规程")
_NORMAL = re.compile(r"未出现|未见异常|并没有|已解决|已经解决|恢复正常|已恢复|未检测到|(?:良率|质量|设备|打码|生产|产线)(?:已经|已|均|都|恢复|已恢复|目前|当前|一切)?正常|无异常|未下降|没有下降|未发生|并未|已排除|排除了|恢复至|回升")


def plan_reads(query: str, mode: str = "auto") -> dict:
    text = normalize(query)
    only_read = mode == "read_only" or bool(_READ_ONLY.search(text))
    incident = bool(_INCIDENT.search(text))
    diagnose = bool(_DIAGNOSIS.search(text))
    propose = bool(_PROPOSAL.search(text))
    normal = bool(_NORMAL.search(text))
    sources = []
    if re.search(r"维修(?:记录|历史|情况|明细|过|次数)|维保|保养记录|历史维修|维修单|修过", text):
        sources.append("maintenance_data")
    if re.search(r"告警|报警|警报|OPT-207|POS-112|TEMP-101", text):
        sources.append("alarm_data")
    if re.search(r"SOP|手册|规范|文档|规程|要求|审批流程|知识库", text):
        sources.append("knowledge_data")
    if re.search(r"良率|质量|合格率|批次|缺陷|台账|设备状态|生产数据|参数", text) and (
        not sources or re.search(r"(?:查|看|列出|以及|和|及|与).{0,6}(?:良率|质量|批次|缺陷|台账)|趋势|统计", text)
    ):
        sources.append("mes_data")
    if normal and not diagnose and not sources:
        sources.append("mes_data")
    lookup = bool(sources and not diagnose and (_LOOKUP.search(text) or only_read or normal or not incident))
    if lookup and (not propose or not incident or only_read or normal or "knowledge_data" in sources):
        return {"intent": "lookup", "collectors": sources, "allow_plan": False, "reason": "按问题查询指定数据源"}
    if not (incident or sources or re.search(r"光路|镜片|打码|激光|产线|设备", text)):
        return {"intent": "clarify", "collectors": [], "allow_plan": False, "reason": "请说明设备、异常现象或需要查询的记录。"}
    # Incident-only submissions retain the original proposal workflow. A request
    # for explanation alone, a negation, or explicit read-only mode always wins.
    allow = incident and not (only_read or normal) and (propose or not diagnose)
    return {"intent": "propose" if allow else "diagnose", "collectors": list(COLLECTORS),
            "allow_plan": allow, "reason": "取证后评估能否提出受控方案" if allow else "只分析原因，不申请任何写操作"}

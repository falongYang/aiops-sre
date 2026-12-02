# -*- coding: utf-8 -*-
"""大模型接入层（OpenAI 兼容协议）+ 离线语义规则推理兜底。

设计原则：
  1. 平台不依赖任何第三方 SDK，标准库 urllib 即可对接任意 OpenAI 兼容端点；
  2. 配置从「配置中心」读取（grp=ai），密钥列 secret=1，列表接口打码；
  3. 未配置、超时、返回非法 JSON 时统一抛 LLMError，由上层降级到
     LocalReasoner —— 保证 CMDB 智能功能在完全离线环境下依然可用；
  4. 所有模型输出都经过白名单校验与字段裁剪（见 cmdb.py），不直接信任。
"""
import json
import re
import time
import urllib.request
import urllib.error

CONFIG_KEYS = ("ai_provider", "ai_endpoint", "ai_api_key", "ai_model", "ai_timeout",
               "ai_temperature", "ai_max_tokens")
SECRET_KEYS = {"ai_api_key"}

# 连通性自检的错误分类：用于控制台给出可执行的修复建议，而不是原始堆栈
def classify_error(msg):
    s = str(msg or "").lower()
    if "未配置" in s:
        return "not_configured", "未配置端点或密钥，当前使用本地语义分析"
    if "401" in s or "403" in s or "unauthorized" in s or "invalid api key" in s:
        return "auth_failed", "密钥无效或无权访问该模型，请检查 API Key"
    if "404" in s or "model" in s and "not found" in s:
        return "model_not_found", "模型名不存在或端点路径不是 /chat/completions"
    if "405" in s or "method not allowed" in s:
        return "bad_endpoint", "端点不支持 POST，请确认填写的是完整的 /chat/completions 地址"
    if "400" in s:
        return "bad_request", "上游拒绝了该请求，请检查模型名与请求参数"
    if "500" in s or "502" in s or "503" in s or "504" in s:
        return "upstream_error", "上游服务暂时异常，稍后会自动重试"
    if "timed out" in s or "timeout" in s:
        return "timeout", "调用超时，可适当增大超时时间或检查网络"
    if "429" in s or "rate" in s:
        return "rate_limited", "触发限流，请稍后重试或降低调用频率"
    if "connection" in s or "dns" in s or "refused" in s or "ssl" in s:
        return "network", "网络不可达或证书异常，请检查端点地址"
    if "响应格式" in s or "json" in s:
        return "bad_response", "上游返回格式不符合 OpenAI 兼容协议"
    return "unknown", "调用失败，已自动降级为本地语义分析"


class LLMError(Exception):
    pass


def _cfg_value(repo, key, default=""):
    try:
        r = repo.get_config(key)
        return (r or {}).get("value", default) or default
    except Exception:
        return default


class LLMEngine:
    """OpenAI 兼容 /chat/completions 客户端。"""

    def __init__(self, repo):
        self.repo = repo

    def config(self, mask=True):
        return {
            "provider": _cfg_value(self.repo, "ai_provider", "rules"),
            "endpoint": _cfg_value(self.repo, "ai_endpoint"),
            "api_key": ("******" if _cfg_value(self.repo, "ai_api_key") else "")
            if mask else _cfg_value(self.repo, "ai_api_key"),
            "model": _cfg_value(self.repo, "ai_model", "hunyuan"),
            "timeout": _cfg_value(self.repo, "ai_timeout", "20"),
            "temperature": _cfg_value(self.repo, "ai_temperature", "0.2"),
            "max_tokens": _cfg_value(self.repo, "ai_max_tokens", "3000"),
        }

    def save_config(self, payload):
        for k in CONFIG_KEYS:
            if k not in payload:
                continue
            if k == "ai_api_key" and str(payload[k]) in ("", "******"):
                continue  # 不打码回写，避免把占位符当成真密钥
            vtype = ("float" if k == "ai_temperature"
                     else "int" if k in ("ai_timeout", "ai_max_tokens") else "text")
            self.repo.set_config("ai", k, payload[k], vtype,
                                 1 if k in SECRET_KEYS else 0,
                                 "CMDB 智能治理：%s" % k)
        return self.config()

    def available(self):
        c = self.config(mask=False)
        return bool(c["endpoint"].startswith(("http://", "https://")) and c["api_key"])

    def _request(self, messages, timeout=None, temperature=None, max_tokens=None):
        """统一发起一次 OpenAI 兼容 /chat/completions 请求，返回 (文本, 元信息)。"""
        c = self.config(mask=False)
        if not (c["endpoint"].startswith(("http://", "https://")) and c["api_key"]):
            raise LLMError("未配置大模型端点或密钥")
        try:
            to = float(timeout or c["timeout"] or 20)
        except (TypeError, ValueError):
            to = 20.0
        try:
            temp = float(temperature if temperature is not None
                         else c["temperature"] or 0.2)
        except (TypeError, ValueError):
            temp = 0.2
        try:
            mt = int(max_tokens if max_tokens is not None else c["max_tokens"] or 3000)
        except (TypeError, ValueError):
            mt = 3000
        mt = max(64, min(mt, 32000))
        body = json.dumps({
            "model": c["model"] or "hunyuan",
            "messages": messages,
            "temperature": temp,
            "max_tokens": mt,
        }, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            c["endpoint"], data=body,
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + c["api_key"]},
            method="POST")
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=to) as f:
                raw = f.read().decode("utf-8", "replace")
        except Exception as e:
            raise LLMError("大模型调用失败: %s" % str(e)[:180])
        try:
            obj = json.loads(raw)
            text = obj["choices"][0]["message"]["content"]
        except Exception as e:
            raise LLMError("大模型响应格式异常: %s" % str(e)[:120])
        usage = obj.get("usage") or {}
        meta = {"engine": "llm", "model": c["model"],
                "elapsed": round(time.time() - t0, 3),
                "raw_chars": len(text), "temperature": temp, "max_tokens": mt,
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "total_tokens": usage.get("total_tokens")}
        return text, meta

    def chat_json(self, system_prompt, user_prompt, timeout=None):
        """结构化 JSON 输出，返回 (dict, meta)；失败抛 LLMError，由调用方降级。"""
        text, meta = self._request(
            [{"role": "system", "content": system_prompt},
             {"role": "user", "content": user_prompt}], timeout=timeout)
        parsed = _extract_json(text)
        if not isinstance(parsed, dict):
            raise LLMError("大模型未返回 JSON 对象")
        return parsed, meta

    def chat_text(self, messages, timeout=None, temperature=None, max_tokens=None):
        """多轮自由文本对话（AI 助手用）。messages = [{role, content}, ...]。

        仅保留最近 20 条、单条截断 12000 字符，避免超出上下文窗口。
        """
        msgs = []
        for m in (messages or []):
            if isinstance(m, dict) and str(m.get("content") or "").strip():
                msgs.append({"role": str(m.get("role") or "user"),
                             "content": str(m["content"])[:12000]})
        msgs = msgs[-20:]
        if not msgs:
            raise LLMError("对话内容为空")
        text, meta = self._request(msgs, timeout=timeout,
                                   temperature=temperature, max_tokens=max_tokens)
        if not str(text).strip():
            raise LLMError("大模型返回空内容")
        return text, meta

    def probe(self, timeout=8):
        """连通性自检：只发最小请求，不抛异常，返回可执行的诊断结论。"""
        c = self.config(mask=False)
        out = {
            "configured": bool(c["endpoint"] and c["api_key"]),
            "available": self.available(), "provider": c["provider"],
            "model": c["model"], "endpoint": c["endpoint"],
            "timeout": c["timeout"], "temperature": c["temperature"],
            "max_tokens": c["max_tokens"], "ok": False,
            "fallback": "调用失败或未配置时自动降级本地语义分析（离线可用）",
        }
        if not out["available"]:
            out["error_type"] = "not_configured"
            out["msg"] = "未配置大模型端点或密钥，当前使用本地语义分析"
            out["elapsed"] = 0
            return out
        t0 = time.time()
        try:
            text, meta = self.chat_text(
                [{"role": "user", "content": "请只回复两个字母：OK"}],
                timeout=timeout, max_tokens=16)
            out.update({"ok": True, "elapsed": meta["elapsed"],
                        "reply": str(text).strip()[:60],
                        "total_tokens": meta.get("total_tokens"),
                        "msg": "连通成功"})
        except Exception as e:
            code, hint = classify_error(str(e))
            out.update({"error_type": code, "msg": hint,
                        "detail": str(e)[:180],
                        "elapsed": round(time.time() - t0, 3)})
        return out


def _extract_json(text):
    """兼容 ```json 包裹 / 前后解释文字，取出第一个完整 JSON 对象。"""
    s = (text or "").strip()
    s = re.sub(r"^```(?:json)?\s*", "", s)
    s = re.sub(r"\s*```$", "", s)
    try:
        return json.loads(s)
    except (ValueError, TypeError):
        pass
    i, j = s.find("{"), s.rfind("}")
    if i >= 0 and j > i:
        try:
            return json.loads(s[i:j + 1])
        except (ValueError, TypeError):
            return None
    return None


# ---------------------------------------------------------------------------
# 离线语义规则引擎（未配置 LLM / LLM 失败时使用）
# ---------------------------------------------------------------------------
MODEL_HINTS = [
    ("database", ("数据库", "mysql", "oracle", "gaussdb", "postgresql", "db2", "redis库")),
    ("middleware", ("中间件", "消息队列", "缓存", "kafka", "redis", "mq", "nginx", "网关")),
    ("cluster", ("集群", "k8s", "kubernetes", "容器平台")),
    ("idc", ("机房", "可用区", "idc", "数据中心")),
    ("host", ("主机", "服务器", "虚拟机", "节点", "vm", "物理机")),
    ("department", ("部门", "事业部")),
    ("biz_system", ("系统", "平台", "门户", "中心", "商城", "应用", "服务", "网", "引擎")),
]

REL_HINTS = [
    ("depends_on", ("依赖", "依赖于", "使用", "读写", "连接", "访问")),
    ("calls", ("调用", "请求", "推送到", "发送到", "调起")),
    ("syncs", ("同步", "同步到", "抽取到", "汇聚到")),
    ("runs_on", ("部署在", "运行于", "运行在", "部署于", "跑在")),
    ("belongs_to", ("隶属于", "归属", "属于", "归口")),
]

TAG_DICTS = {
    "业务域": [
        (("物流", "速递", "履约", "调度", "仓储", "跨境", "票务"), "物流与履约"),
        (("数据", "数仓", "湖仓", "指标", "元数据", "治理", "血缘", "主数据", "计算"), "数据域"),
        (("门户", "权限", "认证", "用户中心", "组织", "审计", "单点登录", "工作流"), "管理支撑域"),
        (("容器", "网关", "注册", "缓存", "存储", "负载", "消息", "链路", "域名", "堡垒"), "基础技术域"),
        (("oa", "erp", "人力", "财务", "档案", "合同", "项目", "邮件", "会议"), "企业职能域"),
        (("金融", "代理", "支付", "电商", "商城"), "金融与电商域"),
    ],
    "技术栈": [
        (("容器", "k8s", "镜像"), "Kubernetes"),
        (("数仓", "离线", "湖仓", "hive", "spark"), "Hive/Spark/Iceberg"),
        (("实时", "流计算", "flink"), "Flink/Kafka"),
        (("消息", "kafka", "mq"), "Kafka"),
        (("缓存", "redis"), "Redis"),
        (("网关", "nginx", "负载"), "Nginx/API Gateway"),
        (("数据库", "mysql", "oracle"), "MySQL/GaussDB"),
        (("门户", "认证", "权限", "单点"), "Spring Security/OAuth2"),
    ],
}


def _name_of(fragment):
    """从文本片段里截出一个合理的资产名（去尾缀标点、关系词、备注）。"""
    s = re.sub(r"[（(].*?[)）]", "", fragment or "")
    s = re.split(r"[,，;；。:：\n\r\t、|]", s)[0].strip()
    s = re.sub(r"^(的|了|和|与|及|由|在|把|将|对|从|系统|平台)+", "", s)
    s = re.sub(r"(上|中|里|时|后|前)$", "", s)
    return s.strip()[:40]


def _model_of(name):
    low = (name or "").lower()
    for key, words in MODEL_HINTS:
        if any(w in low for w in words):
            return key
    return "biz_system"


class LocalReasoner:
    """纯标准库的语义推理：关键词/句式 → CI 与关系候选；标签词典 → 标签建议。"""

    name = "rules"

    def extract(self, text, catalog=None):
        catalog = catalog or {}
        models = set(catalog.get("models") or list(dict.fromkeys(
            [k for k, _ in MODEL_HINTS] + ["biz_system", "app_module", "network", "storage"])))
        rels = set(catalog.get("rel_types") or [k for k, _ in REL_HINTS])
        cis, relations, seen_ci = [], [], set()

        def add_ci(name, model_key=None, evidence=""):
            n = _name_of(name)
            if len(n) < 2:
                return None
            mk = model_key or _model_of(n)
            if mk not in models:
                mk = "biz_system"
            key = (mk, n)
            if key in seen_ci:
                return n
            seen_ci.add(key)
            attrs = {"ip": ""}
            ips = re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", evidence)
            if ips:
                attrs["ip"] = ips[0]
            cis.append({"model_key": mk, "name": n, "attrs": attrs,
                        "evidence": evidence.strip()[:120], "confidence": 0.72})
            return n

        # 按句切分，逐句找关系动词
        sentences = re.split(r"[。；;\n\r]+", text or "")
        for sent in sentences:
            sent = sent.strip()
            if len(sent) < 4:
                continue
            # IP 单独资产
            for ip in re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", sent):
                add_ci("主机-" + ip, "host", sent)
            for rel_key, words in REL_HINTS:
                if rel_key not in rels:
                    continue
                pattern = r"([^,，;；。:：\s]{2,24}?)\s*(" + "|".join(
                    re.escape(w) for w in sorted(words, key=len, reverse=True)) + \
                    r")\s*([^,，;；。:：]{2,40})"
                for m in re.finditer(pattern, sent):
                    a, verb, b = m.group(1), m.group(2), m.group(3)
                    na, nb = add_ci(a, evidence=sent), add_ci(b, evidence=sent)
                    if not na or not nb or na == nb:
                        continue
                    relations.append({"rel_key": rel_key, "src_name": na,
                                      "dst_name": nb, "evidence": (a + verb + b)[:120],
                                      "confidence": 0.78})
        return {"cis": cis[:60], "rels": relations[:80],
                "engine": self.name, "note": "本地语义规则引擎（离线可用）"}

    def suggest_tags(self, cis, dims=None):
        dims = dims or ["业务域", "技术栈", "重要等级", "环境", "责任团队", "合规等级"]
        out = []
        for ci in cis:
            name = (ci.get("name") or "").lower()
            attrs = ci.get("attrs") or {}
            dept = str(attrs.get("dept") or "")
            tags = {}
            if "业务域" in dims:
                v = ""
                for words, label in TAG_DICTS["业务域"]:
                    if any(w in name for w in words):
                        v = label
                        break
                if not v:
                    for words, label in TAG_DICTS["业务域"]:
                        if any(w in dept for w in words):
                            v = label
                            break
                tags["业务域"] = v or ("综合支撑域" if "综合" in dept else "基础技术域")
            if "技术栈" in dims:
                tags["技术栈"] = next((label for words, label in TAG_DICTS["技术栈"]
                                      if any(w in name for w in words)), "Java/Spring Cloud")
            if "重要等级" in dims:
                alerts = float(attrs.get("alerts") or 0)
                if alerts >= 100:
                    tags["重要等级"] = "核心"
                elif alerts >= 40:
                    tags["重要等级"] = "重要"
                else:
                    tags["重要等级"] = "一般"
            if "环境" in dims:
                tags["环境"] = "非生产" if any(
                    w in name for w in ("测试", "预发", "灰度", "dev", "test")) else "生产"
            if "责任团队" in dims:
                tags["责任团队"] = str(attrs.get("owner") or dept[:2] + "运维组" or "平台运维组")
            if "合规等级" in dims:
                tags["合规等级"] = "等保三级" if tags.get("重要等级") == "核心" else "等保二级"
            out.append({"id": ci.get("id"), "name": ci.get("name"),
                        "tags": tags, "confidence": 0.82})
        return {"items": out, "engine": self.name,
                "note": "本地语义规则引擎（离线可用）"}

# -*- coding: utf-8 -*-
"""月度告警汇报：基于真实引擎 / 工单状态机 / 数据底座的统计与 HTML 导出。

- 本期（指定月份）核心数字全部来自实时引擎与工单快照，反映平台真实态势；
- 近 6 月趋势中「本月」为真实值，历史月份为基于当前基线的确定性演示序列；
- to_html() 生成自包含 HTML 文档（智能运维主题），可由浏览器直接打印 / 另存为 PDF / 转 Word。
"""
import time
import html
import datetime

from . import data as D

GREEN = "#009B4D"
GREEN_D = "#007a3c"
GREEN_L = "#e6f6ee"
AMBER = "#FF9F40"
RED = "#E84C3D"
GRAY = "#95A5A6"

STATUS_COLOR = {"正常": GREEN, "预警": AMBER, "告警": RED, "离线": GRAY}
LEVEL_COLOR = {"紧急": RED, "严重": "#E67E22", "一般": "#F2C94C", "提示": "#4A90D9"}
TICKET_COLOR = {"待处理": AMBER, "处理中": "#4A90D9", "已恢复": GREEN, "已关闭": GRAY}


class MonthlyReport:
    def __init__(self, store, engine, tickets, lake, iam):
        self.store = store
        self.engine = engine
        self.tickets = tickets
        self.lake = lake
        self.iam = iam

    # ---------------- 统计 ----------------
    def build(self, tenant_id, month=None):
        t = tenant_id or "hq"
        if month is None:
            month = time.strftime("%Y-%m")
        now = time.strftime("%Y-%m-%d %H:%M:%S")

        # 真实数据
        self.engine.evaluate(t)
        active = self.engine.active_alerts(t)        # list[dict]
        est = self.engine.stats(t)                    # {total, by_level, rules}
        by_level = est.get("by_level", {})
        tks = self.tickets.list(t) if self.tickets else []
        st = self.store.stats(t)                      # {systems, alerts, metrics, abnormal}
        dept = self.store.dept_summary(t)
        top = self.store.top10_by_alerts(t)           # [SysState]
        systems = self.store.systems(t)
        avg_health = round(sum(s.health for s in systems) / max(1, len(systems)), 4)

        total_alerts = st["alerts"]
        total_tickets = len(tks)
        closed = [x for x in tks if x["status"] in ("已关闭", "已恢复")]
        resolve_rate = round(len(closed) / total_tickets * 100, 1) if total_tickets else 0.0

        # 部门维度
        dept_tickets = {}
        for x in tks:
            d = self._dept_of(x.get("system"), systems)
            dept_tickets.setdefault(d, []).append(x)
        by_dept = []
        for d in dept:
            dt = dept_tickets.get(d["dept"], [])
            dr = [x for x in dt if x["status"] in ("已关闭", "已恢复")]
            rate = round(len(dr) / len(dt) * 100, 1) if dt else 0.0
            by_dept.append({
                "dept": d["dept"], "systems": d["systems"], "alerts": d["alerts"],
                "metrics": d["metrics"], "tickets": len(dt), "resolved": len(dr), "rate": rate,
            })

        # TOP10 业务系统
        top10 = []
        for i, s in enumerate(top, 1):
            top10.append({
                "rank": i, "system": s.name, "dept": s.dept, "alerts": s.alerts,
                "metrics": s.metrics, "status": s.status, "health": s.health,
            })

        # 工单明细
        tickets_view = []
        for x in sorted(tks, key=lambda z: z.get("created", 0), reverse=True):
            tickets_view.append({
                "id": x["id"], "title": x["title"], "system": x["system"],
                "level": x["level"], "status": x["status"], "owner": x["owner"],
                "created": time.strftime("%Y-%m-%d %H:%M", time.localtime(x.get("created", 0))),
                "alert_id": x.get("alert_id") or "",
            })

        trend = self._trend(t, month, total_alerts, total_tickets)

        return {
            "meta": {
                "tenant": t,
                "tenantName": self.iam.tenants.get(t, t) if self.iam else t,
                "month": month,
                "generatedAt": now,
                "dataSource": "本期为实时引擎快照（真实）；历史趋势为基于基线的演示序列",
            },
            "kpi": {
                "totalAlerts": total_alerts,
                "activeAlerts": est["total"],
                "totalTickets": total_tickets,
                "resolvedTickets": len(closed),
                "resolveRate": resolve_rate,
                "byLevel": by_level,
                "avgHealth": avg_health,
                "systems": st["systems"],
                "metrics": st["metrics"],
            },
            "byDept": by_dept,
            "top10": top10,
            "tickets": tickets_view,
            "trend": trend,
            "notes": [
                "本期（%s）告警与工单数据来源于规则引擎与工单状态机的实时快照，反映当前平台真实态势。" % month,
                "近 6 月趋势中本月为真实值，历史月份为基于当前基线的确定性演示序列，用于呈现走势。",
                "处置率 = (已关闭 + 已恢复) 工单 ÷ 工单总数。",
            ],
        }

    def _dept_of(self, sysname, systems):
        for s in systems:
            if s.name == sysname:
                return s.dept
        return "-"

    def _trend(self, t, month, cur_alerts, cur_tickets):
        y, m = month.split("-")
        base = D.RNG("monthly-trend-%s-%s" % (t, month))
        d = datetime.date(int(y), int(m), 1)
        labels = []
        for _ in range(6):
            labels.insert(0, d.strftime("%Y-%m"))
            first = d.replace(day=1)
            last_month = first - datetime.timedelta(days=1)
            d = last_month.replace(day=1)
        seq = []
        for i, lab in enumerate(labels):
            if lab == month:
                seq.append({"month": lab, "alerts": cur_alerts, "tickets": cur_tickets, "real": True})
            else:
                a = max(0, int(cur_alerts * (0.62 + 0.08 * i) + base.range(-40, 40)))
                tk = max(0, int(cur_tickets * (0.5 + 0.1 * i) + base.range(-3, 3)))
                seq.append({"month": lab, "alerts": a, "tickets": tk, "real": False})
        return seq

    # ---------------- HTML 导出 ----------------
    @staticmethod
    def _bar(value, maxv, color, suffix=""):
        pct = 0
        if maxv and value:
            pct = max(0, min(100, round(value / maxv * 100)))
        return ('<div class="bar"><i style="width:%d%%;background:%s"></i>'
                '<span>%s%s</span></div>' % (pct, color, html.escape(str(value)), suffix))

    def to_html(self, report):
        m = report["meta"]
        k = report["kpi"]
        by_level = k.get("byLevel", {})
        level_str = " · ".join("%s %d" % (lv, by_level.get(lv, 0))
                               for lv in ("紧急", "严重", "一般") if by_level.get(lv))
        max_dept_alert = max([d["alerts"] for d in report["byDept"]] + [1])
        max_top = max([x["alerts"] for x in report["top10"]] + [1])
        max_trend = max([t["alerts"] for t in report["trend"]] + [1])

        # 部门告警条形
        dept_bars = ""
        for d in report["byDept"]:
            dept_bars += ('<tr><td>%s</td><td>%d</td><td>%s</td></tr>'
                          % (html.escape(d["dept"]), d["alerts"],
                             self._bar(d["alerts"], max_dept_alert, GREEN)))

        # TOP10
        top_rows = ""
        for x in report["top10"]:
            color = STATUS_COLOR.get(x["status"], GRAY)
            top_rows += ('<tr><td>%d</td><td>%s</td><td>%s</td>'
                         '<td>%s</td><td><span class="bdg" style="background:%s">%s</span></td>'
                         '<td>%.1f%%</td></tr>'
                         % (x["rank"], html.escape(x["system"]), html.escape(x["dept"]),
                            x["alerts"], color, html.escape(x["status"]), x["health"] * 100))

        # 趋势
        trend_rows = ""
        for t in report["trend"]:
            tag = '<span class="real">真实</span>' if t["real"] else '<span class="sim">演示</span>'
            trend_rows += ('<tr><td>%s %s</td><td>%s</td><td>%s</td></tr>'
                           % (html.escape(t["month"]), tag,
                              self._bar(t["alerts"], max_trend, GREEN),
                              self._bar(t["tickets"], max([x["tickets"] for x in report["trend"]] + [1]), AMBER)))

        # 工单明细
        tk_rows = ""
        for x in report["tickets"][:30]:
            c = TICKET_COLOR.get(x["status"], GRAY)
            tk_rows += ('<tr><td>%s</td><td>%s</td><td>%s</td>'
                        '<td><span class="bdg" style="background:%s">%s</span></td>'
                        '<td>%s</td><td>%s</td></tr>'
                        % (html.escape(x["id"]), html.escape(x["system"]), html.escape(x["level"]),
                           c, html.escape(x["status"]), html.escape(x["owner"]), html.escape(x["created"])))
        tk_more = ('<p class="muted">（仅展示前 30 条，共 %d 条工单）</p>' % len(report["tickets"])) if len(report["tickets"]) > 30 else ""

        notes = "".join("<li>%s</li>" % html.escape(n) for n in report["notes"])

        tpl = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>月度告警汇报 - {tenant} - {month}</title>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;color:#1a1a1a;background:#fff;padding:0}}
.wrap{{max-width:1040px;margin:0 auto;padding:28px 34px 60px}}
.head{{border-left:8px solid {green};padding:6px 0 6px 16px;margin-bottom:18px}}
.head h1{{font-size:24px;color:#000}}
.head .sub{{color:#6b7280;font-size:13px;margin-top:6px;line-height:1.7}}
.kpis{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:18px 0 26px}}
.kpi{{border:1px solid #e5e7eb;border-radius:10px;padding:14px 16px}}
.kpi .l{{font-size:12px;color:#6b7280}}
.kpi .v{{font-size:26px;font-weight:800;color:{green_d};margin-top:6px}}
.kpi .s{{font-size:11px;color:#6b7280;margin-top:2px}}
.sec{{margin:22px 0}}
.sec h2{{font-size:17px;color:#000;border-bottom:2px solid {green};padding-bottom:6px;margin-bottom:12px}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th,td{{padding:8px 10px;border-bottom:1px solid #eef0f1;text-align:left}}
th{{background:#fafafa;color:#000}}
.bar{{position:relative;background:#eef0f1;border-radius:5px;height:18px;min-width:120px;overflow:hidden;display:inline-block;width:160px;vertical-align:middle}}
.bar>i{{position:absolute;left:0;top:0;height:100%;display:block}}
.bar>span{{position:absolute;right:6px;top:0;line-height:18px;font-size:11px;color:#1a1a1a}}
.bdg{{display:inline-block;padding:2px 9px;border-radius:20px;font-size:12px;color:#fff;font-weight:600}}
.real{{background:{green_l};color:{green_d};padding:1px 7px;border-radius:4px;font-size:11px}}
.sim{{background:#eef0f1;color:#7f8c8d;padding:1px 7px;border-radius:4px;font-size:11px}}
.muted{{color:#6b7280;font-size:12px;margin-top:6px}}
.notes{{background:#fafafa;border:1px solid #e5e7eb;border-radius:8px;padding:12px 18px;font-size:12.5px;color:#374151;line-height:1.8}}
.notes li{{margin-left:18px}}
.foot{{margin-top:30px;color:#9aa3ad;font-size:11px;text-align:center}}
@media print{{body{{padding:0}}.wrap{{padding:14px 20px}}}}
</style></head>
<body><div class="wrap">
  <div class="head">
    <h1>智能运维监控平台 · 月度告警汇报</h1>
    <div class="sub">
      租户：{tenantName}（{tenant}）&nbsp;|&nbsp;统计月份：{month}&nbsp;|&nbsp;生成时间：{gen}<br>
      数据口径：{ds}
    </div>
  </div>

  <div class="kpis">
    <div class="kpi"><div class="l">本月告警总数</div><div class="v">{totalAlerts}</div><div class="s">累计告警量</div></div>
    <div class="kpi"><div class="l">活跃告警（引擎触发）</div><div class="v">{activeAlerts}</div><div class="s">{level}</div></div>
    <div class="kpi"><div class="l">工单总数 / 已处置</div><div class="v">{totalTickets} / {resolved}</div><div class="s">处置率 {rate}%</div></div>
    <div class="kpi"><div class="l">平均健康度</div><div class="v">{health}%</div><div class="s">纳管系统 {systems} 套</div></div>
  </div>

  <div class="sec">
    <h2>一、近 6 月告警与工单趋势</h2>
    <table><thead><tr><th>月份</th><th>告警数</th><th>工单数</th></tr></thead>
    <tbody>{trend_rows}</tbody></table>
  </div>

  <div class="sec">
    <h2>二、各部门告警与处置情况</h2>
    <table><thead><tr><th>部门</th><th>告警数</th><th>分布</th></tr></thead>
    <tbody>{dept_bars}</tbody></table>
  </div>

  <div class="sec">
    <h2>三、告警 TOP10 业务系统</h2>
    <table><thead><tr><th>排名</th><th>业务系统</th><th>归属部门</th><th>告警数</th><th>状态</th><th>健康度</th></tr></thead>
    <tbody>{top_rows}</tbody></table>
  </div>

  <div class="sec">
    <h2>四、工单处置明细</h2>
    <table><thead><tr><th>工单号</th><th>业务系统</th><th>级别</th><th>状态</th><th>负责人</th><th>创建时间</th></tr></thead>
    <tbody>{tk_rows}</tbody></table>
    {tk_more}
  </div>

  <div class="sec">
    <h2>五、数据说明</h2>
    <div class="notes"><ul>{notes}</ul></div>
  </div>

  <div class="foot">本报告由智能运维监控平台自动生成 · 智能运维主题</div>
</div></body></html>"""
        return tpl.format(
            green=GREEN, green_d=GREEN_D, green_l=GREEN_L,
            tenant=html.escape(m["tenant"]), tenantName=html.escape(m["tenantName"]),
            month=html.escape(m["month"]), gen=html.escape(m["generatedAt"]), ds=html.escape(m["dataSource"]),
            totalAlerts=k["totalAlerts"], activeAlerts=k["activeAlerts"],
            totalTickets=k["totalTickets"], resolved=k["resolvedTickets"],
            rate=k["resolveRate"], health="%.1f" % (k["avgHealth"] * 100), systems=k["systems"],
            level=level_str or "-",
            trend_rows=trend_rows, dept_bars=dept_bars, top_rows=top_rows,
            tk_rows=tk_rows, tk_more=tk_more, notes=notes,
        )

    # ---------------- DOCX 导出（标准库无依赖，OOXML） ----------------
    @staticmethod
    def _docx_esc(s):
        s = "" if s is None else str(s)
        return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                 .replace('"', "&quot;").replace("'", "&apos;"))

    @classmethod
    def to_docx(cls, report):
        """将月度报告渲染为真实 .docx（Word）文档字节流，纯标准库生成。"""
        import io, zipfile
        m = report["meta"]
        k = report["kpi"]
        by_level = k.get("byLevel", {})
        level_str = " · ".join("%s %d" % (lv, by_level.get(lv, 0))
                               for lv in ("紧急", "严重", "一般") if by_level.get(lv))

        def para(text, style=None, size=None):
            ppr = '<w:pStyle w:val="%s"/>' % style if style else ""
            rpr = ""
            if size:
                rpr = '<w:sz w:val="%d"/><w:szCs w:val="%d"/>' % (size, size)
            run = ('<w:r>%s<w:t xml:space="preserve">%s</w:t></w:r>'
                   % (("<w:rPr>%s</w:rPr>" % rpr) if rpr else "", cls._docx_esc(text)))
            return "<w:p>%s%s</w:p>" % (("<w:pPr>%s</w:pPr>" % ppr) if ppr else "", run)

        def cell(text, bold=False, width=2200):
            rpr = "<w:rPr><w:b/></w:rPr>" if bold else ""
            return ('<w:tc><w:tcPr><w:tcW w:w="%d" w:type="dxa"/></w:tcPr>'
                    '<w:p><w:r>%s<w:t xml:space="preserve">%s</w:t></w:r></w:p></w:tc>'
                    % (width, rpr, cls._docx_esc(text)))

        def table(headers, rows, widths=None):
            n = len(headers)
            if widths is None:
                widths = [int(9000 / n)] * n
            grid = "".join('<w:gridCol w:w="%d"/>' % w for w in widths)
            borders = ('<w:tblBorders>'
                       '<w:top w:val="single" w:sz="4" w:space="0" w:color="BFBFBF"/>'
                       '<w:left w:val="single" w:sz="4" w:space="0" w:color="BFBFBF"/>'
                       '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="BFBFBF"/>'
                       '<w:right w:val="single" w:sz="4" w:space="0" w:color="BFBFBF"/>'
                       '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="BFBFBF"/>'
                       '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="BFBFBF"/>'
                       '</w:tblBorders>')
            hdr = "<w:tr><w:trPr><w:tblHeader/></w:trPr>%s</w:tr>" % "".join(
                cell(h, bold=True, width=widths[i]) for i, h in enumerate(headers))
            body = ""
            for r in rows:
                body += "<w:tr>%s</w:tr>" % "".join(
                    cell(str(r[i]) if i < len(r) else "", width=widths[i]) for i in range(n))
            return ('<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/>%s</w:tblPr>'
                    '<w:tblGrid>%s</w:tblGrid>%s%s</w:tbl>' % (borders, grid, hdr, body))

        body = []
        body.append(para("智能运维监控平台 · 月度告警汇报", style="Heading1"))
        body.append(para("租户：%s（%s）    统计月份：%s    生成时间：%s"
                         % (m["tenantName"], m["tenant"], m["month"], m["generatedAt"])))
        body.append(para("数据口径：%s" % m["dataSource"], size=18))
        body.append(para(""))

        body.append(para("一、核心指标", style="Heading2"))
        kpi_rows = [
            ["本月告警总数", "%d" % k["totalAlerts"], "累计告警量"],
            ["活跃告警（引擎触发）", "%d" % k["activeAlerts"], level_str or "-"],
            ["工单总数 / 已处置", "%d / %d" % (k["totalTickets"], k["resolvedTickets"]), "处置率 %.1f%%" % k["resolveRate"]],
            ["平均健康度", "%.1f%%" % (k["avgHealth"] * 100), "纳管系统 %d 套" % k["systems"]],
        ]
        body.append(table(["指标", "数值", "说明"], kpi_rows, widths=[2600, 3200, 3200]))

        body.append(para("二、近 6 月告警与工单趋势", style="Heading2"))
        tr_rows = [[t["month"], "%d" % t["alerts"], "%d" % t["tickets"], "真实" if t["real"] else "演示"]
                   for t in report["trend"]]
        body.append(table(["月份", "告警数", "工单数", "口径"], tr_rows, widths=[2200, 2200, 2200, 2400]))

        body.append(para("三、各部门告警与处置情况", style="Heading2"))
        d_rows = [[d["dept"], "%d" % d["systems"], "%d" % d["alerts"], "%d" % d["metrics"],
                   "%d" % d["tickets"], "%.1f%%" % d["rate"]] for d in report["byDept"]]
        body.append(table(["部门", "系统数", "告警数", "指标数", "工单数", "处置率"], d_rows,
                          widths=[1800, 1400, 1400, 1400, 1400, 1600]))

        body.append(para("四、告警 TOP10 业务系统", style="Heading2"))
        t_rows = [[str(x["rank"]), x["system"], x["dept"], "%d" % x["alerts"],
                   x["status"], "%.1f%%" % (x["health"] * 100)] for x in report["top10"]]
        body.append(table(["排名", "业务系统", "归属部门", "告警数", "状态", "健康度"], t_rows,
                          widths=[1200, 2400, 2000, 1400, 1400, 1600]))

        body.append(para("五、工单处置明细（前 30）", style="Heading2"))
        tk = report["tickets"][:30]
        tk_rows = [[x["id"], x["system"], x["level"], x["status"], x["owner"], x["created"]] for x in tk]
        body.append(table(["工单号", "业务系统", "级别", "状态", "负责人", "创建时间"], tk_rows,
                          widths=[1600, 2000, 1200, 1400, 1400, 1400]))

        body.append(para("六、数据说明", style="Heading2"))
        for n in report["notes"]:
            body.append(para("• " + n, size=18))

        document = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body>' + "".join(body) +
            '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
            '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
            'w:header="708" w:footer="708" w:gutter="0"/></w:sectPr>'
            '</w:body></w:document>'
        )
        content_types = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            '</Types>'
        )
        rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '</Relationships>'
        )
        doc_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            '</Relationships>'
        )
        styles = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
            '<w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri"/><w:sz w:val="21"/></w:rPr></w:style>'
            '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/>'
            '<w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:before="240" w:after="120"/>'
            '<w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/><w:sz w:val="36"/><w:color w:val="009B4D"/></w:rPr></w:style>'
            '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/>'
            '<w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:before="180" w:after="80"/>'
            '<w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:b/><w:sz w:val="28"/></w:rPr></w:style>'
            '</w:styles>'
        )

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", content_types)
            z.writestr("_rels/.rels", rels)
            z.writestr("word/document.xml", document)
            z.writestr("word/_rels/document.xml.rels", doc_rels)
            z.writestr("word/styles.xml", styles)
        return buf.getvalue()

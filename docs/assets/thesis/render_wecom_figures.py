from __future__ import annotations

import html
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent
TMP = ROOT / ".tmp-wecom-figures"

BLUE, BLUE_FILL = "#2563EB", "#EFF6FF"
TEAL, TEAL_FILL = "#0F766E", "#ECFDF5"
PURPLE, PURPLE_FILL = "#6D28D9", "#F5F3FF"
ORANGE, ORANGE_FILL = "#C2410C", "#FFF7ED"
SLATE, SLATE_FILL = "#475569", "#F8FAFC"
INK, MUTED, LINE = "#0F172A", "#64748B", "#CBD5E1"

MARKER_COLORS = {
    BLUE: "arrow-blue",
    TEAL: "arrow-teal",
    PURPLE: "arrow-purple",
    ORANGE: "arrow-orange",
    SLATE: "arrow-slate",
}


def esc(value: str) -> str:
    return html.escape(str(value), quote=True)


def box(x, y, w, h, title, sub="", edge=BLUE, fill=BLUE_FILL, *, title_size=36,
        sub_size=23, radius=22, lw=3, extra=""):
    return f"""
<div class="node" style="left:{x}px;top:{y}px;width:{w}px;height:{h}px;border-color:{edge};background:{fill};border-radius:{radius}px;border-width:{lw}px;{extra}">
  <div class="node-title" style="font-size:{title_size}px">{esc(title)}</div>
  {f'<div class="node-sub" style="font-size:{sub_size}px">{sub}</div>' if sub else ''}
</div>"""


def badge(x, y, number, color=ORANGE, size=46):
    return (
        f'<div class="badge" style="left:{x-size/2}px;top:{y-size/2}px;width:{size}px;height:{size}px;'
        f'line-height:{size}px;background:{color};font-size:{size*0.42}px">{number}</div>'
    )


def svg_arrow(x1, y1, x2, y2, color=SLATE, *, dash=False, label="", lx=None, ly=None,
              width=4, curve=0):
    marker = MARKER_COLORS.get(color, "arrow-slate")
    dash_attr = 'stroke-dasharray="14 12"' if dash else ""
    if curve:
        cx = (x1 + x2) / 2 + curve
        cy = (y1 + y2) / 2
        path = f"M {x1} {y1} Q {cx} {cy} {x2} {y2}"
    else:
        path = f"M {x1} {y1} L {x2} {y2}"
    out = f'<path d="{path}" fill="none" stroke="{color}" stroke-width="{width}" {dash_attr} marker-end="url(#{marker})"/>'
    if label:
        lx = x1 + (x2 - x1) * 0.5 if lx is None else lx
        ly = y1 + (y2 - y1) * 0.5 - 18 if ly is None else ly
        out += f'<text x="{lx}" y="{ly}" class="alabel" fill="{color}" font-size="22">{esc(label)}</text>'
    return out


def svg_marker(color: str, marker_id: str) -> str:
    return f"""
<marker id="{marker_id}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
  <path d="M 0 0 L 10 5 L 0 10 z" fill="{color}"/>
</marker>"""


def page(title: str, subtitle: str, width: int, height: int, body: str, svg: str) -> str:
    return f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<style>
  * {{ box-sizing: border-box; }}
  html, body {{ width: {width}px; height: {height}px; margin: 0; overflow: hidden; background: #fff; }}
  body {{ font-family: "Source Han Sans VF", "Source Han Sans", sans-serif; color: {INK}; }}
  .title {{ position: absolute; left: 100px; top: 62px; font-size: 62px; line-height: 1.2; font-weight: 700; letter-spacing: .5px; }}
  .subtitle {{ position: absolute; left: 102px; top: 150px; font-size: 26px; line-height: 1.4; color: {MUTED}; }}
  .node {{ position: absolute; z-index: 2; display: flex; flex-direction: column; align-items: center; justify-content: center; border-style: solid; padding: 18px 24px; text-align: center; }}
  .node-title {{ font-weight: 700; line-height: 1.28; }}
  .node-sub {{ margin-top: 12px; color: {MUTED}; line-height: 1.32; white-space: pre-line; }}
  .badge {{ position: absolute; z-index: 5; border-radius: 999px; color: #fff; text-align: center; font-weight: 700; border: 3px solid #fff; }}
  .alabel {{ paint-order: stroke; stroke: #fff; stroke-width: 7px; stroke-linejoin: round; font-weight: 600; text-anchor: middle; }}
  .caption {{ position: absolute; z-index: 4; color: {MUTED}; font-size: 24px; line-height: 1.5; }}
  .rule {{ position: absolute; z-index: 3; border-top: 2px dashed #E2E8F0; }}
  .note {{ position: absolute; z-index: 2; left: 100px; right: 100px; bottom: 52px; padding: 22px 30px; border: 2px solid #E2E8F0; border-radius: 18px; background: #F8FAFC; color: {SLATE}; font-size: 24px; line-height: 1.45; }}
  .svg {{ position: absolute; z-index: 1; left: 0; top: 0; pointer-events: none; }}
  .platform {{ position: absolute; z-index: 0; border: 3px dashed #E2E8F0; border-radius: 28px; background: #FCFDFE; }}
  .small {{ color: {MUTED}; font-size: 21px; }}
</style>
<body>
<div class="title">{esc(title)}</div>
<div class="subtitle">{esc(subtitle)}</div>
{body}
<svg class="svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg">
  <defs>{''.join(svg_marker(c, m) for c, m in MARKER_COLORS.items())}</defs>
  {svg}
</svg>
</body></html>"""


def render(name: str, content: str, width: int, height: int) -> Path:
    TMP.mkdir(exist_ok=True)
    html_path = TMP / f"{name}.html"
    png_path = OUT / f"{name}.png"
    html_path.write_text(content, encoding="utf-8")
    cmd = [
        "chromium-browser", "--headless", "--no-sandbox", "--disable-gpu",
        "--hide-scrollbars", f"--window-size={width},{height}",
        f"--screenshot={png_path}", f"file://{html_path}",
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return png_path


def fig13() -> str:
    body = []
    # 顶部的告警与入口
    body += [
        box(100, 330, 760, 220, "Prometheus / Alertmanager", "告警规则 · Firing / Resolved", BLUE, BLUE_FILL),
        box(1020, 330, 900, 220, "AIOps 告警接入", "POST /api/alerts/webhook\n落盘 alerts.jsonl", TEAL, TEAL_FILL),
        box(2200, 330, 700, 220, "企业微信智能机器人", "长连接 · 单聊入口", PURPLE, PURPLE_FILL),
        box(3000, 330, 500, 220, "值班人", "自然语言回复", SLATE, SLATE_FILL),
    ]
    # 桥接是双向控制面
    body += [
        box(1020, 800, 900, 260, "企微桥接服务", "轮询 /api/alerts/recent\n命令解析 · 任务轮询 · 结果回传", ORANGE, ORANGE_FILL),
        box(2200, 800, 700, 260, "单聊会话", "推送告警 + 回复提示\n「诊断」/「处理」", PURPLE, PURPLE_FILL),
        box(3000, 800, 500, 260, "文本结果", "根因 · 处置\n工单状态", SLATE, SLATE_FILL),
    ]
    # 底部编排与存储
    body += [
        f'''<div class="node" style="left:100px;top:1390px;width:1550px;height:430px;border-color:{PURPLE};background:{PURPLE_FILL};align-items:flex-start;justify-content:flex-start;padding:30px 38px">
  <div style="font-size:38px;font-weight:700;line-height:1.25">三岗协同编排</div>
  <div style="font-size:23px;color:{MUTED};line-height:1.35;margin-top:8px">调度 → 诊断 → 处置；停在人工审批，不自动执行</div>
</div>''',
        box(1800, 1580, 700, 160, "多岗任务 API", "POST /api/team/jobs\nsource=wecom", TEAL, TEAL_FILL,
            title_size=28, sub_size=18),
        box(2600, 1580, 900, 160, "工单 / 证据存储", "TicketStore · transitions · evidence", SLATE, SLATE_FILL,
            title_size=28, sub_size=19),
    ]
    # 三个岗位
    roles = [
        (150, "复盘调度岗", "定级 / 派单", BLUE, BLUE_FILL),
        (640, "诊断岗", "只读取证", TEAL, TEAL_FILL),
        (1130, "处置岗", "方案 / 审批项", ORANGE, ORANGE_FILL),
    ]
    for x, title, sub, edge, fill in roles:
        body.append(box(x, 1580, 400, 160, title, sub, edge, fill, title_size=26, sub_size=17))

    # 平台边界
    body.append('<div class="platform" style="left:70px;top:290px;width:2820px;height:850px"></div>')

    svg = []
    svg.append(svg_arrow(860, 440, 1020, 440, BLUE, label="firing", lx=940, ly=405))
    svg.append(svg_arrow(1470, 550, 1470, 800, TEAL, dash=True, label="GET recent", lx=1560, ly=650))
    svg.append(svg_arrow(1920, 930, 2200, 930, ORANGE, label="markdown", lx=2060, ly=895))
    svg.append(svg_arrow(2900, 930, 3000, 930, PURPLE, label="推送", lx=2950, ly=895))
    svg.append(svg_arrow(3150, 800, 3150, 550, ORANGE, label="最终回复", lx=3290, ly=680))
    svg.append(
        f'<path d="M 3380 550 L 3380 1150 L 1920 1150" fill="none" stroke="{ORANGE}" '
        f'stroke-width="4" stroke-dasharray="14 12" marker-end="url(#arrow-orange)"/>'
    )
    svg.append(f'<text x="2500" y="1112" class="alabel" fill="{ORANGE}" font-size="22">回复「处理」/「诊断」</text>')
    svg.append(svg_arrow(1470, 1060, 2150, 1580, ORANGE, label="启动", lx=1840, ly=1380))
    svg.append(svg_arrow(1800, 1660, 1650, 1660, TEAL, label="", lx=1725, ly=1625))
    svg.append(svg_arrow(1650, 1660, 2600, 1660, PURPLE, label="保存工单", lx=2230, ly=1620))
    svg.append(svg_arrow(1470, 1060, 2600, 1580, ORANGE, dash=True, label="GET /jobs/{id}", lx=2200, ly=1390))

    # 手工角色间箭头
    svg.append(svg_arrow(550, 1660, 640, 1660, SLATE, lx=595, ly=1625))
    svg.append(svg_arrow(1040, 1660, 1130, 1660, SLATE, lx=1085, ly=1625))

    body += [
        badge(940, 300, 1, BLUE),
        badge(1560, 690, 2, TEAL),
        badge(2060, 760, 3, ORANGE),
        badge(2450, 1170, 4, PURPLE),
        badge(1840, 1450, 5, TEAL),
        badge(2800, 1450, 6, ORANGE),
        '<div class="note">受控边界：诊断工具只读；处置停在 awaiting_approval；任务失败回传原因，不把「已中止」伪装成完成。</div>',
    ]
    return page("图 13  企业微信告警 → 多岗协同闭环架构",
                "告警源只负责产生事件；AIOps 负责取证、编排与审计；企业微信只做入口与结果回传。",
                3600, 2100, "\n".join(body), "\n".join(svg))


def fig14() -> str:
    # 12 列坐标按 3600 宽映射
    xs = [330, 960, 1580, 2240, 2860, 3320]
    labels = [
        ("Alertmanager", "告警源", BLUE, BLUE_FILL),
        ("AIOps API", "告警 / 任务接口", TEAL, TEAL_FILL),
        ("WeCom Bridge", "长连接桥接", ORANGE, ORANGE_FILL),
        ("企业微信单聊", "值班人入口", PURPLE, PURPLE_FILL),
        ("三岗编排", "调度 / 诊断 / 处置", PURPLE, PURPLE_FILL),
        ("存储层", "alerts.jsonl / case.json", SLATE, SLATE_FILL),
    ]
    body = []
    for x, (name, sub, edge, fill) in zip(xs, labels):
        body.append(box(x - 125, 300, 250, 120, name, sub, edge, fill, title_size=20, sub_size=15, radius=16, lw=2))

    # lifelines
    lifelines = []
    for x in xs:
        lifelines.append(f'<line x1="{x}" y1="445" x2="{x}" y2="1690" stroke="{LINE}" stroke-width="3" stroke-dasharray="12 12"/>')

    def m(x1, x2, y, label, color=SLATE, *, dash=False, lx=None, ly=None):
        return svg_arrow(x1, y, x2, y, color, dash=dash, label=label, lx=lx, ly=ly, width=3.5)

    svg = []
    svg += lifelines
    svg.append(m(xs[0], xs[1], 600, "① POST /api/alerts/webhook · firing", BLUE, lx=(xs[0] + xs[1]) / 2, ly=560))
    svg.append(m(xs[1], xs[5], 700, "② 落盘 alerts.jsonl", TEAL, lx=(xs[1] + xs[5]) / 2, ly=660))
    svg.append(m(xs[2], xs[1], 800, "③ GET /api/alerts/recent", ORANGE, dash=True, lx=(xs[1] + xs[2]) / 2, ly=760))
    svg.append(m(xs[2], xs[3], 900, "④ 推送告警 + 「回复处理」提示", ORANGE, lx=(xs[2] + xs[3]) / 2, ly=860))
    svg.append(m(xs[3], xs[2], 1000, "⑤ 回复「处理」/「诊断」", PURPLE, lx=(xs[2] + xs[3]) / 2, ly=960))
    svg.append(m(xs[2], xs[1], 1100, "⑥ POST /api/team/jobs · source=wecom", ORANGE, lx=(xs[1] + xs[2]) / 2, ly=1060))
    svg.append(m(xs[1], xs[4], 1200, "⑦ 调度 → 诊断 → 处置", PURPLE, lx=(xs[1] + xs[4]) / 2, ly=1160))
    svg.append(m(xs[4], xs[5], 1300, "⑧ 保存 case / transitions", SLATE, lx=(xs[4] + xs[5]) / 2, ly=1260))
    svg.append(m(xs[2], xs[1], 1400, "⑨ GET /api/team/jobs/{id}", ORANGE, dash=True, lx=(xs[1] + xs[2]) / 2, ly=1360))
    svg.append(m(xs[2], xs[3], 1500, "⑩ 结果文本：根因 / 处置 / 状态", ORANGE, lx=(xs[2] + xs[3]) / 2, ly=1460))

    body += [
        '<div class="rule" style="left:300px;top:1640px;width:3000px"></div>',
        '<div class="caption" style="left:100px;top:1710px">竖向阶段：通知 → 控制 → 回传</div>',
        '<div class="note">关键修复：no_progress 兜底前补齐 tool_calls 对应的 tool 消息；失败任务回传原因；处置停在 awaiting_approval。</div>',
    ]
    return page("图 14  企业微信告警 → 多岗协同时序",
                "同一个单聊完成「告警推送 → 文本指令 → 任务编排 → 结果回传」，桥接只做协议与状态转换。",
                3600, 1900, "\n".join(body), "\n".join(svg))


def fig15() -> str:
    steps = [
        ("告警产生", "Prometheus / Alertmanager", BLUE, BLUE_FILL),
        ("单聊触达", "企业微信机器人", PURPLE, PURPLE_FILL),
        ("自然语言指令", "处理 / 诊断", ORANGE, ORANGE_FILL),
        ("多岗会诊", "调度 → 诊断 → 处置", PURPLE, PURPLE_FILL),
        ("人工审批", "受控执行", ORANGE, ORANGE_FILL),
        ("采证关单", "症状探针 / 证据", TEAL, TEAL_FILL),
    ]
    body = []
    x, y, w, h, gap = 100, 560, 520, 220, 32
    for i, (title, sub, edge, fill) in enumerate(steps):
        left = x + i * (w + gap)
        body.append(box(left, y, w, h, title, sub, edge, fill, title_size=30, sub_size=20))
        body.append(badge(left + 60, y - 18, i + 1, edge, 52))
        if i < len(steps) - 1:
            body.append(f'<div class="caption" style="left:{left + w + 4}px;top:{y + 92}px;font-size:34px;color:{SLATE}">→</div>')

    # 边界带
    body += [
        '<div class="rule" style="left:1150px;top:850px;width:1450px;border-color:#F59E0B"></div>',
        '<div class="caption" style="left:1620px;top:880px;color:#C2410C">AI 只读取证 / 编排</div>',
        '<div class="rule" style="left:2410px;top:900px;width:870px;border-color:#F59E0B"></div>',
        '<div class="caption" style="left:2550px;top:930px;color:#C2410C">人工审批 / 执行边界</div>',
    ]

    cards = [
        ("入口极简", "告警即入口，单聊即控制面；<br>不要求值班人先打开控制台。", BLUE, BLUE_FILL),
        ("边界清晰", "诊断只读；处置需审批；<br>执行有白名单与显式目标。", ORANGE, ORANGE_FILL),
        ("结果可追溯", "每次结论落到工单 / 证据 / transitions；<br>失败原因也回传，不伪装成功。", TEAL, TEAL_FILL),
    ]
    for i, (title, text, edge, fill) in enumerate(cards):
        left = 100 + i * 1160
        body.append(f'<div class="node" style="left:{left}px;top:1010px;width:1080px;height:360px;border-color:{edge};background:{fill};align-items:flex-start;justify-content:flex-start;padding:42px 46px">')
        body.append(f'<div style="font-size:34px;font-weight:700;color:{INK}">{esc(title)}</div>')
        body.append(f'<div style="font-size:24px;line-height:1.6;color:{SLATE};margin-top:26px">{text}</div>')
        body.append('</div>')

    body += [
        '<div class="note">设计原则：先保证可解释与可审计，再逐步提高自动化率。</div>',
    ]
    return page("图 15  告警 → 行动：入口极简，边界清晰，结果可追溯",
                "把「告警」从被动通知变成可执行入口，但不把「自动化」变成「无人负责」。",
                3600, 1800, "\n".join(body), "")


def main() -> None:
    rendered = [
        ("fig13-wecom-alert-architecture", fig13()),
        ("fig14-wecom-conversation-flow", fig14()),
        ("fig15-alert-action-principles", fig15()),
    ]
    for name, content in rendered:
        path = render(name, content, 3600, 2100 if name.startswith("fig13") else 1900 if name.startswith("fig14") else 1800)
        print(path, path.stat().st_size)


if __name__ == "__main__":
    main()

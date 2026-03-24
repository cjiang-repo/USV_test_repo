"""
Generate USV Cluster Intelligent O&M System PPT presentation.
"""
from pptx import Presentation
from pptx.util import Inches, Pt, Emu
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt
import copy

# ── colour palette ──────────────────────────────────────────────────────────
NAVY   = RGBColor(0x0D, 0x2C, 0x54)   # dark navy  – slide backgrounds
OCEAN  = RGBColor(0x00, 0x5F, 0x8A)   # mid blue   – accent bars / titles
TEAL   = RGBColor(0x00, 0x9B, 0xB4)   # teal       – highlights
WHITE  = RGBColor(0xFF, 0xFF, 0xFF)
LGRAY  = RGBColor(0xEC, 0xF0, 0xF1)   # light grey – body bg
DGRAY  = RGBColor(0x2C, 0x3E, 0x50)   # dark grey  – body text
ORANGE = RGBColor(0xF3, 0x9C, 0x12)   # accent

W = Inches(13.33)   # widescreen 16:9
H = Inches(7.5)


# ── helpers ──────────────────────────────────────────────────────────────────
def add_rect(slide, l, t, w, h, fill, alpha=None):
    shape = slide.shapes.add_shape(1, l, t, w, h)   # MSO_SHAPE_TYPE.RECTANGLE
    shape.line.fill.background()
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill
    return shape


def add_text(slide, text, l, t, w, h, size=18, bold=False, color=WHITE,
             align=PP_ALIGN.LEFT, wrap=True):
    txb = slide.shapes.add_textbox(l, t, w, h)
    tf = txb.text_frame
    tf.word_wrap = wrap
    p = tf.paragraphs[0]
    p.alignment = align
    run = p.add_run()
    run.text = text
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color
    return txb


def title_slide_bg(slide):
    """Full navy background + teal accent strip at bottom."""
    add_rect(slide, 0, 0, W, H, NAVY)
    add_rect(slide, 0, H - Inches(0.6), W, Inches(0.6), TEAL)


def section_bg(slide):
    """Light grey body area, navy header band."""
    add_rect(slide, 0, 0, W, H, LGRAY)
    add_rect(slide, 0, 0, W, Inches(1.4), NAVY)
    add_rect(slide, 0, Inches(1.4), Inches(0.08), H - Inches(1.4), TEAL)


def slide_header(slide, title, subtitle=""):
    section_bg(slide)
    add_text(slide, title, Inches(0.3), Inches(0.18), W - Inches(0.6),
             Inches(0.7), size=28, bold=True, color=WHITE)
    if subtitle:
        add_text(slide, subtitle, Inches(0.3), Inches(0.88),
                 W - Inches(0.6), Inches(0.45), size=14, color=TEAL)


def bullet_box(slide, items, l, t, w, h, title="", bg=WHITE):
    add_rect(slide, l, t, w, h, bg)
    top = t + Inches(0.15)
    if title:
        add_text(slide, title, l + Inches(0.15), top,
                 w - Inches(0.3), Inches(0.4), size=14, bold=True, color=OCEAN)
        top += Inches(0.42)
    for item in items:
        add_text(slide, "▸  " + item, l + Inches(0.18), top,
                 w - Inches(0.36), Inches(0.38), size=12, color=DGRAY)
        top += Inches(0.36)


def kv_table(slide, rows, l, t, w, row_h=Inches(0.48)):
    """Two-column key-value table."""
    col_w = [w * 0.42, w * 0.58]
    for i, (k, v) in enumerate(rows):
        bg = WHITE if i % 2 == 0 else LGRAY
        add_rect(slide, l, t + i * row_h, col_w[0], row_h, bg)
        add_rect(slide, l + col_w[0], t + i * row_h, col_w[1], row_h, bg)
        add_text(slide, k, l + Inches(0.1), t + i * row_h + Inches(0.05),
                 col_w[0] - Inches(0.2), row_h - Inches(0.1),
                 size=12, bold=True, color=OCEAN)
        add_text(slide, v, l + col_w[0] + Inches(0.1),
                 t + i * row_h + Inches(0.05),
                 col_w[1] - Inches(0.2), row_h - Inches(0.1),
                 size=12, color=DGRAY)


# ════════════════════════════════════════════════════════════════════════════
prs = Presentation()
prs.slide_width  = W
prs.slide_height = H
blank = prs.slide_layouts[6]   # completely blank


# ── Slide 1  Cover ──────────────────────────────────────────────────────────
s = prs.slides.add_slide(blank)
title_slide_bg(s)
# decorative circles
for cx, cy, r, col in [
    (Inches(11.5), Inches(1.2), Inches(2.4), OCEAN),
    (Inches(12.2), Inches(2.0), Inches(1.5), TEAL),
    (Inches(1.2),  Inches(6.8), Inches(1.8), OCEAN),
]:
    sh = s.shapes.add_shape(9, cx - r/2, cy - r/2, r, r)   # oval
    sh.fill.solid(); sh.fill.fore_color.rgb = col
    sh.line.fill.background()
    sh.fill.fore_color.theme_color  # no-op, just keeps solid

add_text(s, "海上无人艇集群智能运维系统",
         Inches(0.8), Inches(1.8), Inches(10), Inches(1.1),
         size=36, bold=True, color=WHITE)
add_text(s, "Marine USV Cluster Intelligent Operations & Maintenance System",
         Inches(0.8), Inches(2.95), Inches(10), Inches(0.6),
         size=20, color=TEAL)
add_rect(s, Inches(0.8), Inches(3.65), Inches(4.0), Inches(0.06), TEAL)
add_text(s, "基于 SADEL 范式的智能化海上无人集群运维平台",
         Inches(0.8), Inches(3.85), Inches(9), Inches(0.5),
         size=15, color=LGRAY)
add_text(s, "2026 · 智能海洋装备研究",
         Inches(0.8), H - Inches(1.0), Inches(6), Inches(0.4),
         size=13, color=WHITE)


# ── Slide 2  目录 ────────────────────────────────────────────────────────────
s = prs.slides.add_slide(blank)
slide_header(s, "目录  |  Agenda")
items = [
    ("01", "项目背景与挑战"),
    ("02", "SADEL 智能运维范式"),
    ("03", "系统总体架构"),
    ("04", "核心子系统详解"),
    ("05", "关键技术亮点"),
    ("06", "REST API 与集成"),
    ("07", "性能指标与 KPI"),
    ("08", "扩展路线图"),
]
cols = 2
col_w = Inches(5.8)
for i, (no, title) in enumerate(items):
    col = i % cols
    row = i // cols
    lx = Inches(0.5) + col * (col_w + Inches(0.6))
    ty = Inches(1.65) + row * Inches(1.2)
    add_rect(s, lx, ty, col_w, Inches(1.0), OCEAN)
    add_text(s, no, lx + Inches(0.15), ty + Inches(0.1),
             Inches(0.6), Inches(0.4), size=22, bold=True, color=TEAL)
    add_text(s, title, lx + Inches(0.7), ty + Inches(0.22),
             col_w - Inches(0.85), Inches(0.5), size=16, bold=True, color=WHITE)


# ── Slide 3  背景与挑战 ───────────────────────────────────────────────────────
s = prs.slides.add_slide(blank)
slide_header(s, "01  项目背景与挑战", "Background & Challenges")

challenges = [
    ("传统运维局限", "被动响应、人工依赖、响应滞后，故障后才维修"),
    ("海洋环境恶劣", "盐雾、浪涌、高湿度加速装备老化，传感器易漂移"),
    ("集群规模扩大", "百艘级集群带来海量遥测数据，人工分析不可行"),
    ("通信不稳定",   "远海区域通信间歇性中断，需自主决策与离线能力"),
]
ty = Inches(1.65)
for k, v in challenges:
    add_rect(s, Inches(0.4), ty, Inches(12.3), Inches(1.05), WHITE)
    add_rect(s, Inches(0.4), ty, Inches(0.06), Inches(1.05), TEAL)
    add_text(s, k, Inches(0.65), ty + Inches(0.08),
             Inches(3.2), Inches(0.4), size=14, bold=True, color=OCEAN)
    add_text(s, v, Inches(0.65), ty + Inches(0.52),
             Inches(11.8), Inches(0.42), size=12, color=DGRAY)
    ty += Inches(1.15)


# ── Slide 4  SADEL 范式 ──────────────────────────────────────────────────────
s = prs.slides.add_slide(blank)
slide_header(s, "02  SADEL 智能运维范式", "Sense → Analyse → Decide → Execute → Learn")

steps = [
    ("S", "Sense\n感知", "遥测采集\nDQR数据质量"),
    ("A", "Analyse\n分析", "健康评分\n故障检测"),
    ("D", "Decide\n决策", "RUL预测\n维护调度"),
    ("E", "Execute\n执行", "任务规划\n编队控制"),
    ("L", "Learn\n学习", "KPI回归\n模型更新"),
]
box_w = Inches(2.2)
box_h = Inches(3.8)
gap   = Inches(0.25)
total = len(steps) * box_w + (len(steps)-1) * gap
start = (W - total) / 2
ty = Inches(1.7)

for i, (letter, name, detail) in enumerate(steps):
    lx = start + i * (box_w + gap)
    add_rect(s, lx, ty, box_w, Inches(0.7), OCEAN)
    add_text(s, letter, lx, ty, box_w, Inches(0.7),
             size=28, bold=True, color=TEAL, align=PP_ALIGN.CENTER)
    add_rect(s, lx, ty + Inches(0.7), box_w, box_h - Inches(0.7), WHITE)
    add_text(s, name, lx + Inches(0.1), ty + Inches(0.78),
             box_w - Inches(0.2), Inches(0.9),
             size=13, bold=True, color=OCEAN)
    add_text(s, detail, lx + Inches(0.1), ty + Inches(1.7),
             box_w - Inches(0.2), Inches(1.7),
             size=11, color=DGRAY)
    # arrow
    if i < len(steps) - 1:
        ax = lx + box_w + Inches(0.05)
        add_text(s, "▶", ax, ty + Inches(1.9),
                 Inches(0.18), Inches(0.35), size=14, color=TEAL)

add_text(s,
         "每个阶段均由事件总线驱动，松耦合设计支持子系统独立扩展与替换",
         Inches(0.5), Inches(6.8), Inches(12.3), Inches(0.45),
         size=12, color=DGRAY, align=PP_ALIGN.CENTER)


# ── Slide 5  总体架构 ────────────────────────────────────────────────────────
s = prs.slides.add_slide(blank)
slide_header(s, "03  系统总体架构", "System Architecture")

# Shore control centre box
add_rect(s, Inches(0.4), Inches(1.6), Inches(12.5), Inches(3.2), WHITE)
add_text(s, "岸基控制中心  Shore Control Centre",
         Inches(0.55), Inches(1.68), Inches(5), Inches(0.35),
         size=12, bold=True, color=OCEAN)

modules = ["Fleet Manager", "Mission Planner/\nExecutor",
           "Predictive\nMaintenance", "Digital Twin\nFleet",
           "Health Monitor", "Telemetry\nCollector", "Fault\nDetector"]
mw = Inches(1.6); mh = Inches(0.9)
mgap = Inches(0.18)
mx0 = Inches(0.55)
my0 = Inches(2.1)
for i, m in enumerate(modules):
    col = i % 4; row = i // 4
    lx = mx0 + col * (mw + mgap)
    ty2 = my0 + row * (mh + Inches(0.15))
    add_rect(s, lx, ty2, mw, mh, OCEAN)
    add_text(s, m, lx + Inches(0.08), ty2 + Inches(0.15),
             mw - Inches(0.16), mh - Inches(0.25),
             size=11, bold=True, color=WHITE, align=PP_ALIGN.CENTER)

# Event bus bar
add_rect(s, Inches(0.4), Inches(4.88), Inches(12.5), Inches(0.32), TEAL)
add_text(s, "Event Bus (Pub/Sub)", Inches(0.5), Inches(4.9),
         Inches(5), Inches(0.28), size=12, bold=True, color=WHITE)

# REST API
add_rect(s, Inches(9.0), Inches(4.88), Inches(3.8), Inches(0.32), OCEAN)
add_text(s, "REST API  /docs", Inches(9.1), Inches(4.9),
         Inches(3.6), Inches(0.28), size=12, bold=True, color=WHITE)

# Mesh network
add_rect(s, Inches(0.4), Inches(5.35), Inches(12.5), Inches(0.28), DGRAY)
add_text(s, "Mesh Network  (UHF / LoRa / Satellite)",
         Inches(0.5), Inches(5.37), Inches(7), Inches(0.24),
         size=11, color=LGRAY)

# USV agents
vessels = ["USV-01\nAgent (FSM)", "USV-02\nAgent (FSM)", "… USV-N\nAgent (FSM)"]
vw = Inches(3.5); vgap = Inches(0.4)
vx0 = Inches(0.5)
for i, v in enumerate(vessels):
    lx = vx0 + i * (vw + vgap)
    add_rect(s, lx, Inches(5.78), vw, Inches(1.3), OCEAN)
    add_text(s, v, lx + Inches(0.1), Inches(5.85),
             vw - Inches(0.2), Inches(1.1),
             size=13, bold=True, color=WHITE, align=PP_ALIGN.CENTER)


# ── Slide 6  核心子系统 (1/2) ────────────────────────────────────────────────
s = prs.slides.add_slide(blank)
slide_header(s, "04  核心子系统详解  (1/2)", "Core Subsystems")

subsystems = [
    ("遥测采集  Telemetry", [
        "DQR 数据质量规则：范围检查 + 冻结传感器检测",
        "序号连续性监测，检测数据包丢失",
        "滚动内存缓冲区，可扩展至 InfluxDB / TimescaleDB",
    ]),
    ("健康监控  Health Monitor", [
        "参数偏差（z-score vs 历史基线）",
        "运行时长 / 设计寿命消耗比",
        "故障历史累积惩罚（时间衰减）",
        "温度线性趋势惩罚",
    ]),
    ("故障检测  Fault Detector", [
        "Layer 1：阈值规则（即时确定性判定）",
        "Layer 2：CUSUM 累积和（捕捉缓慢漂移）",
        "Layer 3：变化率检测（捕捉突变/阶跃）",
        "Layer 4：互相关检测（跨传感器一致性）",
    ]),
]
col_w2 = Inches(3.9)
gap2   = Inches(0.22)
lx0    = Inches(0.4)
for i, (title, bullets) in enumerate(subsystems):
    lx = lx0 + i * (col_w2 + gap2)
    bullet_box(s, bullets, lx, Inches(1.65), col_w2,
               H - Inches(1.65) - Inches(0.2), title=title)


# ── Slide 7  核心子系统 (2/2) ────────────────────────────────────────────────
s = prs.slides.add_slide(blank)
slide_header(s, "04  核心子系统详解  (2/2)", "Core Subsystems (continued)")

subsystems2 = [
    ("预测性维护  Predictive Maintenance", [
        "EWMA 平滑 + 线性回归估算 RUL",
        "RUL < 72h 自动生成维护任务",
        "高/严重故障直接触发紧急维护",
        "可替换为 LSTM / Transformer 模型",
    ]),
    ("任务规划  Mission Planner", [
        "巡逻：最近邻 TSP 优化航点顺序",
        "区域调查：Boustrophedon 割草机分解",
        "搜救：扩展方形搜索（SAR 标准）",
        "护航：领航跟随 + 编队几何计算",
    ]),
    ("数字孪生  Digital Twin", [
        "3-DOF 水面艇操纵物理模型",
        "纵荡 / 横荡 / 艏摇 实时仿真",
        "位置偏差 > 50m 持续 > 30s → 事件告警",
        "前瞻仿真：轨迹 & 电量消耗预测",
    ]),
]
col_w2 = Inches(3.9)
gap2   = Inches(0.22)
lx0    = Inches(0.4)
for i, (title, bullets) in enumerate(subsystems2):
    lx = lx0 + i * (col_w2 + gap2)
    bullet_box(s, bullets, lx, Inches(1.65), col_w2,
               H - Inches(1.65) - Inches(0.2), title=title)


# ── Slide 8  关键技术亮点 ────────────────────────────────────────────────────
s = prs.slides.add_slide(blank)
slide_header(s, "05  关键技术亮点", "Key Technology Highlights")

highlights = [
    ("🔁 事件驱动架构",
     "Pub/Sub 事件总线实现子系统松耦合，支持异步处理与水平扩展"),
    ("📡 Mesh 网格通信",
     "Bellman-Ford 最短路由；自由空间路径损耗物理模型；\nUHF / LoRa / 卫星多链路自适应切换"),
    ("🤖 有限状态机 (FSM)",
     "每艘无人艇拥有显式 FSM，防止非法状态转换，支持自动故障恢复"),
    ("📊 四层故障检测",
     "阈值 + CUSUM + 变化率 + 互相关，覆盖突发与渐变两类故障模式"),
    ("🔮 RUL 预测引擎",
     "EWMA 退化模型 + 线性回归，可无缝替换深度学习模型"),
    ("🌊 3-DOF 数字孪生",
     "水面艇操纵方程实时仿真，支持轨迹推演与偏差告警"),
]
rh = Inches(1.02)
rw = Inches(6.0)
gap3 = Inches(0.22)
ty = Inches(1.65)
for i, (title, desc) in enumerate(highlights):
    col = i % 2; row = i // 2
    lx = Inches(0.4) + col * (rw + gap3)
    ly = ty + row * (rh + Inches(0.1))
    add_rect(s, lx, ly, rw, rh, WHITE)
    add_rect(s, lx, ly, Inches(0.06), rh, TEAL)
    add_text(s, title, lx + Inches(0.18), ly + Inches(0.06),
             rw - Inches(0.3), Inches(0.38), size=13, bold=True, color=OCEAN)
    add_text(s, desc, lx + Inches(0.18), ly + Inches(0.48),
             rw - Inches(0.3), Inches(0.46), size=11, color=DGRAY)


# ── Slide 9  REST API ────────────────────────────────────────────────────────
s = prs.slides.add_slide(blank)
slide_header(s, "06  REST API 端点总览", "REST API Endpoints")

endpoints = [
    ("GET  /fleet",                    "舰队就绪报告"),
    ("GET  /fleet/vessels",            "所有无人艇列表"),
    ("POST /fleet/vessels/{id}/command","发送指令（返港 / 紧急停车）"),
    ("GET  /fleet/alerts",             "活跃告警列表"),
    ("GET  /health/{vessel_id}",       "部件健康详情"),
    ("POST /missions/patrol",          "创建巡逻任务"),
    ("POST /missions/survey",          "创建调查任务"),
    ("POST /missions/sar",             "创建搜救任务"),
    ("GET  /maintenance/tasks",        "待执行维护任务"),
    ("GET  /maintenance/rul",          "剩余寿命报告"),
    ("GET  /analytics/kpi",            "舰队 KPI 报告"),
    ("GET  /comms/topology",           "通信网格拓扑"),
    ("GET  /twins/{id}/predict",       "数字孪生轨迹预测"),
]
# split into 2 columns
half = len(endpoints) // 2 + len(endpoints) % 2
col_w3 = Inches(6.1)
row_h3 = Inches(0.37)
for idx, (ep, desc) in enumerate(endpoints):
    col = 0 if idx < half else 1
    row = idx if idx < half else idx - half
    lx = Inches(0.4) + col * (col_w3 + Inches(0.35))
    ly = Inches(1.65) + row * row_h3
    bg = WHITE if row % 2 == 0 else LGRAY
    add_rect(s, lx, ly, col_w3, row_h3, bg)
    add_text(s, ep, lx + Inches(0.1), ly + Inches(0.03),
             Inches(3.0), row_h3 - Inches(0.06), size=11,
             bold=True, color=OCEAN)
    add_text(s, desc, lx + Inches(3.1), ly + Inches(0.03),
             Inches(3.0), row_h3 - Inches(0.06), size=11, color=DGRAY)

add_text(s, "FastAPI 自动生成 OpenAPI 文档  →  http://localhost:8000/docs",
         Inches(0.4), H - Inches(0.55), Inches(10), Inches(0.35),
         size=12, color=OCEAN)


# ── Slide 10  KPI & 性能指标 ─────────────────────────────────────────────────
s = prs.slides.add_slide(blank)
slide_header(s, "07  性能指标与 KPI", "Performance Metrics & KPIs")

kpis = [
    ("MTBF",    "平均故障间隔时间",    "Mean Time Between Failures"),
    ("MTTR",    "平均修复时间",        "Mean Time To Repair"),
    ("Ao",      "运行可用性",          "Ao = MTBF / (MTBF + MTTR)"),
    ("任务完成率", "Mission Success Rate", "成功完成任务数 / 总任务数"),
    ("预防性维护比率", "PM Ratio",     "主动维护次数 / 总维护次数"),
    ("RUL 精度",  "RUL Accuracy",     "预测寿命 vs 实际寿命偏差 %"),
]
kpi_w = Inches(3.85)
kpi_h = Inches(1.5)
kpi_gap = Inches(0.2)
tx0 = Inches(0.4)
ty0 = Inches(1.7)
for i, (name, en, formula) in enumerate(kpis):
    col = i % 3; row = i // 3
    lx = tx0 + col * (kpi_w + kpi_gap)
    ly = ty0 + row * (kpi_h + kpi_gap)
    add_rect(s, lx, ly, kpi_w, kpi_h, WHITE)
    add_rect(s, lx, ly, kpi_w, Inches(0.42), OCEAN)
    add_text(s, name, lx + Inches(0.12), ly + Inches(0.05),
             kpi_w - Inches(0.24), Inches(0.35),
             size=16, bold=True, color=WHITE)
    add_text(s, en, lx + Inches(0.12), ly + Inches(0.5),
             kpi_w - Inches(0.24), Inches(0.35),
             size=12, color=TEAL)
    add_text(s, formula, lx + Inches(0.12), ly + Inches(0.9),
             kpi_w - Inches(0.24), Inches(0.5),
             size=11, color=DGRAY)


# ── Slide 11  扩展路线图 ─────────────────────────────────────────────────────
s = prs.slides.add_slide(blank)
slide_header(s, "08  扩展路线图", "Extension Roadmap")

phases = [
    ("近期  Phase 1", [
        "InfluxDB / TimescaleDB 时序数据持久化",
        "Grafana 实时监控大屏对接",
        "完善单元测试覆盖率 > 90%",
    ]),
    ("中期  Phase 2", [
        "LSTM / Transformer RUL 预测模型集成",
        "多目标任务调度（OR-Tools MILP）",
        "ROS2 硬件接口适配层",
    ]),
    ("远期  Phase 3", [
        "AIS 目标跟踪与态势感知",
        "强化学习自适应编队控制",
        "故障树分析（FTA）自动生成",
        "多海域跨集群协同运维",
    ]),
]
col_w4 = Inches(3.9)
gap4   = Inches(0.25)
for i, (phase, items) in enumerate(phases):
    lx = Inches(0.4) + i * (col_w4 + gap4)
    add_rect(s, lx, Inches(1.65), col_w4, Inches(0.55), OCEAN)
    add_text(s, phase, lx + Inches(0.15), Inches(1.68),
             col_w4 - Inches(0.3), Inches(0.45),
             size=15, bold=True, color=WHITE)
    add_rect(s, lx, Inches(2.2), col_w4,
             H - Inches(2.2) - Inches(0.2), WHITE)
    ty2 = Inches(2.35)
    for item in items:
        add_text(s, "✔  " + item, lx + Inches(0.18), ty2,
                 col_w4 - Inches(0.36), Inches(0.52),
                 size=12, color=DGRAY)
        ty2 += Inches(0.58)


# ── Slide 12  Thank You ──────────────────────────────────────────────────────
s = prs.slides.add_slide(blank)
title_slide_bg(s)
add_text(s, "谢  谢", Inches(0.8), Inches(2.0), Inches(11), Inches(1.2),
         size=48, bold=True, color=WHITE, align=PP_ALIGN.CENTER)
add_text(s, "Thank You", Inches(0.8), Inches(3.3), Inches(11), Inches(0.7),
         size=24, color=TEAL, align=PP_ALIGN.CENTER)
add_rect(s, Inches(4.0), Inches(4.1), Inches(5.33), Inches(0.06), TEAL)
add_text(s,
         "海上无人艇集群智能运维系统  |  SADEL 智能运维范式",
         Inches(0.8), Inches(4.3), Inches(11), Inches(0.5),
         size=14, color=LGRAY, align=PP_ALIGN.CENTER)
add_text(s, "MIT License  ·  2026 · 智能海洋装备研究",
         Inches(0.8), H - Inches(1.0), Inches(11), Inches(0.4),
         size=12, color=WHITE, align=PP_ALIGN.CENTER)


# ── Save ─────────────────────────────────────────────────────────────────────
out = "/home/user/USV_test_repo/USV_智能运维系统_PPT.pptx"
prs.save(out)
print(f"Saved → {out}  ({prs.slides.__len__()} slides)")

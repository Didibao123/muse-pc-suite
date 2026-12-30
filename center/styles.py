"""设计系统（视觉精修定版）：
色彩：浅 #f5f5f7 底 / 白卡 / #1d1d1f 字 / #5f5f66 次级 / 绿仅表开与正常 / 红仅表危险；
深 #1c1c1e 底 / #2c2c2e 卡 / #f5f5f7 字 / #a1a1a6 次级。无装饰色、无渐变、无描边，靠底色分层。
字号层级：标题28/700、卡题16/600、正文14、次级12、指标20/700、导航15。
间距节奏：页边距36/30、卡内18/16、行18/12、卡距14、行距12。圆角：卡18、行16、按钮/开关胶囊。
图标：不用彩色素材，导航纯文字+选中底色，状态用圆点与胶囊色标（纯黑描边线条风的克制版）。
样式集中处：浅色 STYLE / 深色 DARK_STYLE 及少量内联样式。
UI 一致性规矩（docs/design-system.md）：新界面必须复用本文件令牌与
widgets.py 组件，禁止在业务代码自创颜色/字号；确需例外（如浮标实心
停止按钮、配对码大字）先在本文件登记令牌并在设计系统文档标注。
按钮层级：primaryBtn=页面主行动（黑/白实心），btn/smallBtn=次级，
approveBtn=批准/同意（绿），dangerBtn=危险（红），toggle=开/关状态，
禁止拿 toggle/approveBtn 当普通行动按钮用。

无障碍（WCAG AA，主要文本/按钮 >= 4.5:1，contrast_ratio 可验）：
次级文字 #5f5f66（原 #6e6e73 在导航底/pill 底只有 4.3-4.46）、
绿字 #1d7434（原 #248a3d 在绿浅底 3.94）、横幅红字 #c0392b
（原 #d64541 在红浅底 3.84）、深色 pillOff/toggle 关字 #b8b8bd
（原 #a1a1a6 在 #3a3a3c 上 4.41）。禁用态文字按 WCAG 豁免不调。
焦点环：按钮/输入/列表预留 2px 透明边框，:focus 时边框变主文字色
（浅 #1d1d1f / 深 #f5f5f7），键盘 Tab 焦点可见且不引起布局抖动。

Qt 层叠教训（必须守）：全局 QWidget 只设字体/文字色（background:transparent），
背景只给根容器 #root、导航 #nav 与卡片 #card/#permRow，标签/框架 transparent，
卡片靠底色分层、不描灰边。后写规则覆盖先写，改样式先查层叠顺序，别先调颜色。
"""

STYLE = """
QWidget { color:#1d1d1f; font-family:"Microsoft YaHei UI","PingFang SC",sans-serif; font-size:14px; background:transparent; }
#root { background:#f5f5f7; }
QLabel, QFrame, QStackedWidget { background:transparent; border:none; }
#nav { background:#ececf0; border:none; }
#brand { font-size:20px; font-weight:700; line-height:1.35; }
#navBtn { background:transparent; color:#1d1d1f; border:2px solid transparent; border-radius:10px; padding:9px 12px; text-align:left; font-size:15px; }
#navBtn:hover { background:#e2e2e8; }
#navBtn:checked { background:#ffffff; font-weight:700; }
#title { font-size:28px; font-weight:700; }
#overall { font-size:13px; font-weight:600; }
#card, #permRow { background:#ffffff; border-radius:18px; border:none; }
#cardTitle { font-size:16px; font-weight:600; }
#cardDesc { color:#5f5f66; font-size:12px; }
#pillOn { background:#e8f6ec; color:#1d7434; border-radius:10px; padding:3px 12px; font-size:12px; font-weight:600; }
#pillOff { background:#f0f0f2; color:#5f5f66; border-radius:10px; padding:3px 12px; font-size:12px; font-weight:600; }
#healthVal { font-size:20px; font-weight:700; }
#btn { background:#f0f0f2; color:#1d1d1f; border:2px solid transparent; border-radius:10px; padding:6px 18px; }
#btn:disabled { color:#a1a1a6; }
#primaryBtn { background:#1d1d1f; color:#ffffff; border:2px solid transparent; border-radius:10px; padding:6px 22px; font-weight:600; }
#primaryBtn:hover { background:#3a3a3c; }
#primaryBtn:disabled { background:#d1d1d6; color:#ffffff; }
#brandSub { color:#5f5f66; font-size:12px; }
#subtitle { color:#5f5f66; font-size:14px; }
#mono { font-size:13px; }
#pairCode { font-size:34px; font-weight:700; letter-spacing:3px; }
#divider { background:#e5e5ea; }
#btn:hover { background:#e9e9ea; }
#smallBtn { background:#f0f0f2; color:#1d1d1f; border:2px solid transparent; border-radius:10px; padding:4px 8px; font-size:13px; }
#smallBtn:hover { background:#e9e9ea; }
#smallBtn:disabled { color:#a1a1a6; }
#toggle { border:2px solid transparent; border-radius:10px; padding:4px 24px; min-width:28px; font-weight:600; font-size:13px; background:#f0f0f2; color:#5f5f66; }
#sec { color:#5f5f66; font-weight:700; font-size:13px; margin-top:6px; }
#search { background:#ffffff; color:#1d1d1f; border:2px solid transparent; border-radius:14px; padding:9px 14px; }
#appList { background:#ffffff; color:#1d1d1f; border:2px solid transparent; border-radius:18px; padding:8px; font-size:14px; }
#appList::item { padding:8px 10px; border-radius:10px; }
#appList::item:hover { background:#f5f5f7; }
#audit { background:#ffffff; color:#1d1d1f; border:2px solid transparent; border-radius:18px; padding:10px 12px; font-size:13px; }
#dangerBtn { background:#fdecea; color:#c0392b; border:2px solid transparent; border-radius:10px; padding:4px 14px; font-weight:600; }
#dangerBtn:hover { background:#fadbd8; }
#approveBtn { background:#e8f6ec; color:#1d7434; border:2px solid transparent; border-radius:10px; padding:4px 14px; font-weight:600; }
#approveBtn:hover { background:#d3f0da; }
#approveBtn:disabled { color:#a1a1a6; }
#banner { background:#fdecea; color:#c0392b; font-weight:700; border-radius:12px; padding:12px; }
QPushButton:focus, QLineEdit:focus, QListWidget:focus, QCheckBox:focus { border:2px solid #1d1d1f; }
#card:focus { border:2px solid #1d1d1f; }
"""

DARK_STYLE = """
QWidget { color:#f5f5f7; font-family:"Microsoft YaHei UI","PingFang SC",sans-serif; font-size:14px; background:transparent; }
#root { background:#1c1c1e; }
QLabel, QFrame, QStackedWidget { background:transparent; border:none; }
#nav { background:#242426; border:none; }
#brand { font-size:20px; font-weight:700; line-height:1.35; color:#f5f5f7; }
#navBtn { background:transparent; color:#f5f5f7; border:2px solid transparent; border-radius:10px; padding:9px 12px; text-align:left; font-size:15px; }
#navBtn:hover { background:#323234; }
#navBtn:checked { background:#3a3a3c; font-weight:700; }
#title { font-size:28px; font-weight:700; color:#f5f5f7; }
#overall { font-size:13px; font-weight:600; }
#card, #permRow { background:#2c2c2e; border-radius:18px; border:none; }
#cardTitle { font-size:16px; font-weight:600; color:#f5f5f7; }
#cardDesc { color:#a1a1a6; font-size:12px; }
#pillOn { background:#1d3a24; color:#4ade80; border-radius:10px; padding:3px 12px; font-size:12px; font-weight:600; }
#pillOff { background:#3a3a3c; color:#b8b8bd; border-radius:10px; padding:3px 12px; font-size:12px; font-weight:600; }
#healthVal { font-size:20px; font-weight:700; color:#f5f5f7; }
#btn { background:#3a3a3c; color:#f5f5f7; border:2px solid transparent; border-radius:10px; padding:6px 18px; }
#btn:disabled { color:#6e6e73; }
#primaryBtn { background:#f5f5f7; color:#1d1d1f; border:2px solid transparent; border-radius:10px; padding:6px 22px; font-weight:600; }
#primaryBtn:hover { background:#e5e5ea; }
#primaryBtn:disabled { background:#48484a; color:#a1a1a6; }
#brandSub { color:#a1a1a6; font-size:12px; }
#subtitle { color:#a1a1a6; font-size:14px; }
#mono { font-size:13px; color:#f5f5f7; }
#pairCode { font-size:34px; font-weight:700; letter-spacing:3px; color:#f5f5f7; }
#divider { background:#3a3a3c; }
#btn:hover { background:#48484a; }
#smallBtn { background:#3a3a3c; color:#f5f5f7; border:2px solid transparent; border-radius:10px; padding:4px 8px; font-size:13px; }
#smallBtn:hover { background:#48484a; }
#smallBtn:disabled { color:#6e6e73; }
#toggle { border:2px solid transparent; border-radius:10px; padding:4px 24px; min-width:28px; font-weight:600; font-size:13px; background:#3a3a3c; color:#b8b8bd; }
#sec { color:#a1a1a6; font-weight:700; font-size:13px; margin-top:6px; }
#search { background:#2c2c2e; color:#f5f5f7; border:2px solid transparent; border-radius:14px; padding:9px 14px; }
#appList { background:#2c2c2e; color:#f5f5f7; border:2px solid transparent; border-radius:18px; padding:8px; font-size:14px; }
#appList::item { padding:8px 10px; border-radius:10px; }
#appList::item:hover { background:#3a3a3c; }
#audit { background:#2c2c2e; color:#e5e5ea; border:2px solid transparent; border-radius:18px; padding:10px 12px; font-size:13px; }
#dangerBtn { background:#3a1d1d; color:#ff6b6b; border:2px solid transparent; border-radius:10px; padding:4px 14px; font-weight:600; }
#dangerBtn:hover { background:#4a2424; }
#approveBtn { background:#1d3a24; color:#4ade80; border:2px solid transparent; border-radius:10px; padding:4px 14px; font-weight:600; }
#approveBtn:hover { background:#265032; }
#approveBtn:disabled { color:#6e6e73; }
#banner { background:#3a1d1d; color:#ff6b6b; font-weight:700; border-radius:12px; padding:12px; }
QPushButton:focus, QLineEdit:focus, QListWidget:focus, QCheckBox:focus { border:2px solid #f5f5f7; }
#card:focus { border:2px solid #f5f5f7; }
"""

# 内联样式（导航底 overall 状态字，深浅各一档保 AA）
OVERALL_OK = "color:#1d7434"
OVERALL_OK_DARK = "color:#4ade80"
OVERALL_OFFLINE = "color:#c0392b"
OVERALL_OFFLINE_DARK = "color:#ff6b6b"

# ---- 设计令牌（业务代码只准引用这里，禁止自创颜色/字号）----
TEXT = "#1d1d1f"          # 浅色主文字 / 深色主按钮底
TEXT_DARK = "#f5f5f7"     # 深色主文字 / 浅色底
SUB = "#5f5f66"           # 浅色次级文字（AA：导航底 5.38 / 白卡 6.33）
SUB_DARK = "#a1a1a6"      # 深色次级文字（卡上 5.42）
SUB_DARK_ON_PILL = "#b8b8bd"  # 深色 pill/toggle 关字（#3a3a3c 上 5.74）
OK = "#248a3d"            # 仅表开与正常（状态点等非文字）
OK_TEXT = "#1d7434"       # 绿字（绿浅底 5.23 / 导航底 4.95）
OK_TEXT_DARK = "#4ade80"  # 深色绿字
DANGER = "#c0392b"        # 仅表危险（红浅底 4.76）
DANGER_SOFT = "#d64541"   # 标注框（屏上可见性，非文字不套 AA）
DANGER_TEXT_DARK = "#ff6b6b"  # 深色红字
WARN = "#e8a13d"          # 仅浮标待确认状态点（例外，见设计系统文档）
# 浮标实心按钮（例外：小尺寸下需一眼可点，见设计系统文档；
# 白字对比度 停止 5.44 / 恢复 5.83，均 AA）
STOP_SOLID, STOP_SOLID_HOVER = "#c0392b", "#a93226"
RESUME_SOLID, RESUME_SOLID_HOVER = "#1d7434", "#17602c"
DOT_COLORS = {"idle": OK, "running": OK, "confirm": WARN,
              "offline": SUB_DARK, "auth": WARN, "stopped": DANGER}
FONT_SIZES = {"title": 28, "brand": 20, "health": 20, "cardTitle": 16,
              "nav": 15, "body": 14, "small": 13, "desc": 12,
              "pairCode": 34}  # pairCode 为登记例外：配对码需大字易读


def toggle_style(on, dark):
    """权限开关按钮的内联样式，按开/关 × 深/浅色（字色均 AA）。"""
    if dark:
        return "background:#1d3a24;color:#4ade80" if on else "background:#3a3a3c;color:#b8b8bd"
    return "background:#e8f6ec;color:#1d7434" if on else "background:#f0f0f2;color:#5f5f66"


def _luminance(hex_color):
    channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    channels = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
                for c in channels]
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast_ratio(foreground, background):
    """WCAG 对比度比值（1-21），AA 正文门槛 4.5。"""
    lum_fg, lum_bg = _luminance(foreground), _luminance(background)
    lighter, darker = max(lum_fg, lum_bg), min(lum_fg, lum_bg)
    return (lighter + 0.05) / (darker + 0.05)

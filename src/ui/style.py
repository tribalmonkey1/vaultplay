"""
ui/style.py — Centralized stylesheet and color tokens for VaultPlay
"""

COLORS = {
    "bg":          "#0e1117",
    "surface":     "#161a23",
    "surface2":    "#1b202a",
    "surface3":    "#262d3a",
    "border":      "rgba(193,205,225,0.15)",
    "accent":      "#ffd16b",
    "accent2":     "#5b8dee",
    "text":        "#e8eaf0",
    "text_muted":  "#98a4b8",
    "text_dim":    "#c4ccda",
    "installed":   "#50e2a5",
    "danger":      "#f87171",
}

STYLESHEET = f"""
* {{
    font-family: "DM Sans", "Segoe UI", sans-serif;
    color: {COLORS['text']};
}}

QMainWindow, QWidget {{
    background: {COLORS['bg']};
}}

QScrollArea, QScrollArea > QWidget > QWidget {{
    background: transparent;
    border: none;
}}

QScrollBar:vertical {{
    background: transparent;
    width: 6px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: {COLORS['surface3']};
    border-radius: 3px;
    min-height: 30px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 6px;
}}
QScrollBar::handle:horizontal {{
    background: {COLORS['surface3']};
    border-radius: 3px;
}}

QTabWidget::pane {{ border: none; border-top: 1px solid {COLORS['border']}; }}
QTabBar::tab {{
    color: {COLORS['text_dim']}; background: {COLORS['surface']};
    padding: 12px 22px; border-bottom: 2px solid transparent;
}}
QTabBar::tab:selected {{ color: white; border-color: {COLORS['accent']}; font-weight: bold; }}
QPushButton:focus, QComboBox:focus, QLineEdit:focus {{ border: 1px solid {COLORS['accent']}; }}
QPushButton:disabled, QCheckBox:disabled {{ color: #858fa2; }}

QLineEdit {{
    background: {COLORS['surface']};
    border: 1px solid {COLORS['border']};
    border-radius: 8px;
    padding: 7px 12px;
    color: {COLORS['text']};
    font-size: 13px;
}}
QLineEdit:focus {{
    border-color: rgba(255,255,255,0.18);
}}
QLineEdit::placeholder {{
    color: {COLORS['text_muted']};
}}

QComboBox {{
    background: {COLORS['surface2']};
    border: 1px solid {COLORS['border']};
    border-radius: 6px;
    padding: 7px 12px;
    color: {COLORS['text']};
    font-size: 13px;
}}
QComboBox:hover {{
    border-color: rgba(255,255,255,0.15);
}}
QComboBox::drop-down {{
    border: none;
    width: 20px;
}}
QComboBox QAbstractItemView {{
    background: {COLORS['surface2']};
    border: 1px solid {COLORS['border']};
    selection-background-color: {COLORS['surface3']};
    color: {COLORS['text']};
    padding: 4px;
}}

QPushButton {{
    background: {COLORS['surface2']};
    border: 1px solid {COLORS['border']};
    border-radius: 8px;
    padding: 8px 18px;
    color: {COLORS['text_dim']};
    font-size: 13px;
}}
QPushButton:hover {{
    background: {COLORS['surface3']};
    color: {COLORS['text']};
    border-color: rgba(255,255,255,0.15);
}}
QPushButton:pressed {{
    background: {COLORS['bg']};
}}

QCheckBox {{
    spacing: 8px;
    color: {COLORS['text_dim']};
    font-size: 13px;
}}
QCheckBox::indicator {{
    width: 15px;
    height: 15px;
    border-radius: 3px;
    border: 1px solid rgba(255,255,255,0.2);
    background: transparent;
}}
QCheckBox::indicator:checked {{
    background: {COLORS['accent']};
    border-color: {COLORS['accent']};
    image: url(none);
}}

QLabel {{
    background: transparent;
    border: none;
}}

QToolTip {{
    background: {COLORS['surface2']};
    color: {COLORS['text']};
    border: 1px solid {COLORS['border']};
    padding: 4px 8px;
    border-radius: 4px;
}}
"""


def review_list_style() -> str:
    return f"""
        QListWidget {{ background:{COLORS['surface']}; border:1px solid {COLORS['border']};
                       border-radius:8px; padding:5px; }}
        QListWidget::item {{ padding:9px; border-radius:5px; }}
        QListWidget::item:selected {{ color:{COLORS['accent']}; background:rgba(232,199,106,0.13); }}
    """


def tooltip_css() -> str:
    """QToolTip block to append to a widget's own stylesheet. Qt styles a
    tooltip with the hovered widget's stylesheet, so an unscoped
    "background: transparent" there gives the tooltip no fill and the app-wide
    QToolTip rule above never applies."""
    return (f"QToolTip {{ background: {COLORS['surface2']}; color: {COLORS['text']};"
            f" border: 1px solid {COLORS['border']}; padding: 4px 8px;"
            f" border-radius: 4px; }}")


def accent_button_style(danger=False) -> str:
    color = COLORS["danger"] if danger else COLORS["accent"]
    text  = "#000000" if not danger else "#ffffff"
    hover = "#f0d47a" if not danger else "#fca5a5"
    return f"""
        QPushButton {{
            background: {color};
            border: none;
            border-radius: 8px;
            padding: 10px 24px;
            color: {text};
            font-family: Rajdhani, sans-serif;
            font-weight: 700;
            font-size: 14px;
            letter-spacing: 1.5px;
        }}
        QPushButton:hover {{
            background: {hover};
        }}
        QPushButton:disabled {{
            background: {COLORS['surface3']};
            color: {COLORS['text_muted']};
        }}
    """


def menu_style() -> str:
    """Shared QMenu stylesheet — right-click menus, bulk menu, sidebar
    collection menu. The selected row gets an accent tint, accent text and
    a left accent bar so it is obvious which item is highlighted."""
    return f"""
        QMenu {{
            background: {COLORS['surface2']};
            border: 1px solid rgba(255,255,255,0.14);
            border-radius: 8px;
            padding: 4px;
            color: {COLORS['text']};
        }}
        QMenu::item {{
            padding: 7px 22px 7px 12px;
            margin: 1px 2px;
            font-size: 12px;
            border-radius: 5px;
            border-left: 3px solid transparent;
            color: {COLORS['text']};
        }}
        QMenu::item:selected {{
            background: rgba(232,199,106,0.22);
            color: {COLORS['accent']};
            border-left: 3px solid {COLORS['accent']};
        }}
        QMenu::item:disabled {{ color: {COLORS['text_muted']}; background: transparent; }}
        QMenu::separator {{
            height: 1px;
            background: rgba(255,255,255,0.10);
            margin: 4px 8px;
        }}
    """


def preselect_first_action(menu) -> None:
    """Highlight the first enabled item so a controller/keyboard user sees
    where they are the moment the menu opens."""
    for a in menu.actions():
        if a.isEnabled() and not a.isSeparator() and a.text():
            menu.setActiveAction(a)
            return

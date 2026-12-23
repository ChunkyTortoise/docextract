"""Shared visual system for the DocExtract AI frontend.

The metaphor is a page being marked up on a desk: cool grey desk, white paper,
ink-blue text. Highlighter yellow has one meaning everywhere, "this value was
read from the document", so do not use it for decoration.
"""

import streamlit as st

INK = "#17203A"
MUTED = "#535E73"
RULE = "#C3CBD3"
PAPER = "#FFFFFF"
ACTION = "#2F45D8"
HIGHLIGHT = "#FFE45C"

# Status colors carry state only. Never reuse them as a series color.
GOOD = "#1B7A4B"
WARN = "#9A5B00"
BAD = "#BC2F2A"

# Categorical order is fixed and validated on white for color-vision deficiency.
SERIES = ["#2F45D8", "#D9730D", "#0E8F6E", "#A23BB0"]

_FONTS_URL = (
    "https://fonts.googleapis.com/css2?"
    "family=Archivo:wdth,wght@75..125,400..700&"
    "family=Courier+Prime:wght@400;700&"
    "family=Source+Serif+4:opsz,wght@8..60,400;8..60,600&display=swap"
)

_CSS = f"""
<style>
@import url('{_FONTS_URL}');

:root {{
    --ink: {INK}; --muted: {MUTED}; --rule: {RULE}; --paper: {PAPER};
    --action: {ACTION}; --mark: {HIGHLIGHT};
    --good: {GOOD}; --warn: {WARN}; --bad: {BAD};
}}

/* Streamlit chrome. Keep the header itself: it holds the sidebar toggle. */
#MainMenu, footer, [data-testid="stAppDeployButton"],
[data-testid="stToolbarActions"], [data-testid="stDecoration"] {{ display: none; }}
[data-testid="stHeader"] {{ background: transparent; }}
[data-testid="stMainBlockContainer"] {{ max-width: 1240px; padding-top: 3rem; }}

/* Type */
.stApp h1 {{
    font-stretch: 118%; font-weight: 650; letter-spacing: -0.025em;
    font-size: clamp(2rem, 4.2vw, 3.1rem); line-height: 1.05; padding: 0 0 .4rem;
}}
.stApp h2, .stApp h3 {{
    font-stretch: 108%; font-weight: 620; letter-spacing: -0.012em; font-size: 1.3rem;
}}
[data-testid="stCaptionContainer"] {{ max-width: 76ch; }}
[data-testid="stCaptionContainer"] {{ opacity: 1; color: var(--muted); }}
[data-testid="stCaptionContainer"] p {{ color: var(--muted); }}
[data-testid="stText"] {{ font-family: inherit; white-space: pre-wrap; max-width: 72ch; }}

/* Sidebar */
[data-testid="stSidebar"] {{ border-right: 1px solid var(--rule); }}
[data-testid="stSidebarHeader"]::before {{
    content: "DocExtract"; font-size: 1.3rem; font-weight: 680; font-stretch: 118%;
    letter-spacing: -0.02em; color: var(--ink);
    background: linear-gradient(var(--mark), var(--mark)) 0 88% / 100% .42em no-repeat;
}}

[data-testid="stSidebar"] [data-testid="stVerticalBlock"] {{ gap: .15rem; }}
[data-testid="stSidebar"] [data-testid="stMarkdownContainer"] strong {{
    display: block; margin-top: 1rem; font-weight: 500; color: var(--muted); font-size: .88rem;
}}
[data-testid="stPageLink-NavLink"][aria-current="page"] {{ background: #DDE3E8; }}

/* Figures: one ruled strip, not a row of boxes */
[data-testid="stMetric"] {{ border-top: 2px solid var(--ink); padding-top: .6rem; }}
[data-testid="stMetricLabel"] p {{ color: var(--muted); }}
[data-testid="stMetricValue"] {{
    font-weight: 620; font-stretch: 108%; letter-spacing: -0.02em; font-size: 1.75rem;
}}

/* Work surfaces are paper, the page behind them is the desk */
[data-testid="stForm"], [data-testid="stExpander"] details,
[data-testid="stTable"], [data-testid="stPlotlyChart"] {{ background: var(--paper); }}
[data-testid="stPlotlyChart"] {{ border: 1px solid var(--rule); border-radius: 4px; }}
[data-testid="stTabs"] [role="tab"] p {{ font-size: 1rem; font-weight: 560; }}

.skeleton {{ background: #D3DADF; border-radius: 3px; height: 1rem; margin: .4rem 0; }}

/* Document beside its fields */
.dx-view {{
    display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
    gap: 2.2rem; align-items: start; color: var(--ink); padding: .5rem 2px 1rem;
}}
.dx-page {{
    background: var(--paper); padding: 2.4rem 2.3rem 2.6rem; font-size: .93rem;
    line-height: 1.55; box-shadow: 0 1px 1px #17203a1f, 0 14px 30px -14px #17203a59;
    overflow-wrap: break-word;
}}
.dx-page.contract {{ font-family: 'Source Serif 4', Georgia, serif; line-height: 1.7; }}
.dx-page.receipt {{
    font-family: 'Courier Prime', 'Courier New', monospace;
    max-width: 23rem; margin: 0 auto; padding: 2rem 1.6rem;
}}
.dx-page p {{ margin: 0 0 .8rem; }}
.dx-page .big {{ font-size: 1.5rem; font-weight: 650; line-height: 1.2; margin-bottom: 1.1rem; }}
.dx-page .center {{ text-align: center; }}
.dx-page .row {{ display: flex; justify-content: space-between; gap: 1.2rem; }}
.dx-page .block {{ margin: 1.3rem 0; }}
.dx-page .sum {{ margin-left: auto; width: min(15rem, 100%); }}
.dx-page .grand {{ border-top: 1.5px solid; margin-top: .4rem; padding-top: .4rem; font-weight: 700; }}
.dx-page table {{ width: 100%; border-collapse: collapse; margin: 0; font-size: inherit; }}
.dx-page th, .dx-page td {{ border: 0; padding: .4rem .5rem .4rem 0; text-align: left; }}
.dx-page th {{ border-bottom: 1.5px solid; font-weight: 600; }}
.dx-page td.n, .dx-page th.n {{ text-align: right; padding: .4rem 0 .4rem .6rem; white-space: nowrap; }}
.dx-page ol {{ margin: 0 0 .8rem; padding-left: 1.3rem; }}
.dx-note {{ color: var(--muted); font-size: .84rem; margin: .9rem 0 0; text-align: center; }}

.dx-mark {{
    background: linear-gradient(var(--mark), var(--mark)) 0 50% / 100% 100% no-repeat;
    padding: .06em .14em; border-radius: 2px;
    -webkit-box-decoration-break: clone; box-decoration-break: clone;
    animation: dx-sweep .45s calc(var(--i) * 85ms + .2s) ease-out backwards;
}}
@keyframes dx-sweep {{ from {{ background-size: 0 100%; }} }}

.stApp .dx-fields, .stApp .dx-steps, .stApp .dx-flow {{ margin: 0; padding: 0; }}
.dx-field {{
    display: grid; grid-template-columns: 8.6rem minmax(0, 1fr) 4.6rem; gap: .9rem;
    padding: .62rem .6rem; border-bottom: 1px solid var(--rule); align-items: baseline;
    border-radius: 2px; cursor: default;
}}
.dx-field dt {{ color: var(--muted); font-weight: 400; margin: 0; }}
.dx-field dd {{ margin: 0; font-weight: 560; overflow-wrap: anywhere; }}
.dx-field dd.c {{
    font-weight: 400; font-size: .88rem; text-align: right; font-variant-numeric: tabular-nums;
}}
.dx-field dd.none {{ color: var(--muted); }}
.dx-field:focus-visible {{ outline: 2px solid var(--action); outline-offset: 1px; }}
.dx-meter {{
    display: block; height: 4px; margin-top: .3rem; background: #CDD5DB; border-radius: 2px;
}}
.dx-meter i {{ display: block; height: 100%; background: var(--ink); border-radius: 2px; }}

/* Scores, traces and the pipeline */
.dx-scores {{ max-width: 40rem; }}
.dx-steps {{ list-style: none; max-width: 52rem; }}
.dx-steps > li {{
    display: grid; grid-template-columns: 2.4rem minmax(0, 1fr); margin: 0; padding: 0 0 1.6rem;
    position: relative;
}}
.dx-steps > li:not(:last-child)::before {{
    content: ""; position: absolute; left: .84rem; top: 1.9rem; bottom: 0;
    width: 1.5px; background: var(--rule);
}}
.dx-steps .num {{
    width: 1.75rem; height: 1.75rem; border-radius: 50%; background: var(--ink); color: #fff;
    display: grid; place-items: center; font-size: .86rem; font-weight: 600;
}}
.dx-steps p {{ margin: 0 0 .55rem; }}
.dx-steps code, .dx-lane code {{
    background: var(--paper); color: var(--ink); padding: .2rem .45rem; border-radius: 3px;
    overflow-wrap: anywhere; font-size: .86rem;
}}
.dx-steps .seen {{ color: var(--muted); }}
.dx-answer {{
    background: var(--paper); padding: 1.3rem 1.5rem; max-width: 52rem; font-size: 1.08rem;
}}

.dx-lane {{
    padding: 1.4rem 0 1.6rem; border-top: 1px solid var(--rule); color: var(--ink);
}}
.dx-lane h3 {{ margin: 0; padding: 0; font-size: 1.1rem; }}
.dx-lane p {{ margin: .2rem 0 1rem; color: var(--muted); font-size: .92rem; }}
.dx-flow {{ list-style: none; display: flex; flex-wrap: wrap; gap: .8rem 1.8rem; overflow-x: clip; }}
.dx-flow li {{
    position: relative; background: var(--paper); padding: .7rem .9rem; margin: 0;
    flex: 1 1 7.2rem; max-width: 13rem; font-weight: 600; line-height: 1.3;
    box-shadow: 0 1px 2px #17203a26;
}}
.dx-flow li span {{
    display: block; font-weight: 400; font-size: .85rem; color: var(--muted); margin-top: .2rem;
}}
.dx-flow li:not(:last-child)::after {{
    content: ""; position: absolute; right: -1.3rem; top: 50%; width: .5rem; height: .5rem;
    border: solid var(--ink); border-width: 1.5px 1.5px 0 0; transform: translateY(-50%) rotate(45deg);
}}
.dx-lane.offline .dx-flow li {{ background: transparent; box-shadow: none; border: 1.5px dashed #8893A3; }}

@media (max-width: 860px) {{
    .dx-view {{ grid-template-columns: minmax(0, 1fr); gap: 1.2rem; }}
    .dx-page {{ padding: 1.5rem 1.2rem; }}
}}
@media (max-width: 480px) {{
    .dx-field {{ grid-template-columns: minmax(0, 1fr) 5.4rem; gap: .1rem 1rem; }}
    .dx-field dt {{ grid-column: 1 / -1; }}
}}
@media (prefers-reduced-motion: reduce) {{ .dx-mark {{ animation: none; }} }}
</style>
"""

_AXIS = {
    "gridcolor": "#E4E8EC",
    "linecolor": RULE,
    "zerolinecolor": RULE,
    "tickfont": {"color": MUTED},
    "automargin": True,
}

PLOTLY_LAYOUT: dict = {
    "template": {
        "layout": {
            "colorway": SERIES,
            "font": {"family": "Archivo, sans-serif", "color": INK, "size": 13},
            "xaxis": {**_AXIS, "showgrid": False},
            "yaxis": _AXIS,
            "margin": {"l": 56, "r": 40, "t": 56, "b": 48},
            "bargap": 0.45,
            "hoverlabel": {"bgcolor": INK, "font": {"color": PAPER}},
        }
    },
    "paper_bgcolor": PAPER,
    "plot_bgcolor": PAPER,
}


def apply_theme() -> None:
    """Inject the shared stylesheet. Base colors come from .streamlit/config.toml."""
    st.html(_CSS)

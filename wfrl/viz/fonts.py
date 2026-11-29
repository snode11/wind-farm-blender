"""Matplotlib font setup for figures with Chinese labels on Windows, macOS and Linux."""

# Matplotlib falls back glyph by glyph through this list, so one entry per
# platform is enough; the Latin fallback stays last.
CJK_SANS_SERIF = (
    "Microsoft YaHei", "SimHei",                                   # Windows
    "PingFang SC", "Hiragino Sans GB", "Heiti TC", "STHeiti",      # macOS
    "Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Zen Hei",  # Linux
    "Arial Unicode MS", "DejaVu Sans",
)


def use_cjk_font(rc=None):
    """Select a sans-serif family that can render Chinese text and ASCII minus signs."""
    if rc is None:
        import matplotlib
        rc = matplotlib.rcParams
    rc["font.family"] = "sans-serif"
    rc["font.sans-serif"] = list(CJK_SANS_SERIF)
    rc["axes.unicode_minus"] = False
    return rc

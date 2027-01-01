"""Server-side SVG charts (no JavaScript, no CDN, works offline).

Small, dependency-free bar-chart renderer. Empty datasets render an
explicit empty-state so charts never look "broken".
"""

from __future__ import annotations

from xml.sax.saxutils import escape

WIDTH = 640
HEIGHT = 260
PADDING = 40


def svg_bar_chart(labels: list[str], values: list[int], *, title: str) -> str:
    """Render a labelled bar chart as an inline SVG string.

    Handles the empty dataset explicitly (a friendly placeholder instead of a
    blank box). Values are expected to be non-negative integers.
    """
    if not labels or not values or max(values) <= 0:
        return (
            f'<svg class="chart" role="img" aria-label="{escape(title)}: no data for this range" '
            f'viewBox="0 0 {WIDTH} {HEIGHT}" width="100%" height="{HEIGHT}">'
            f'<text x="{WIDTH // 2}" y="{HEIGHT // 2}" text-anchor="middle" '
            'fill="#5c6159" font-size="14">No data for the selected range</text></svg>'
        )

    inner_w = WIDTH - 2 * PADDING
    inner_h = HEIGHT - 2 * PADDING
    n = len(values)
    slot = inner_w / n
    bar_w = min(slot * 0.7, 60.0)
    peak = max(values)

    parts = [
        f'<svg class="chart" role="img" aria-label="{escape(title)}" '
        f'viewBox="0 0 {WIDTH} {HEIGHT}" width="100%" height="{HEIGHT}">',
        f'<text x="{WIDTH // 2}" y="20" text-anchor="middle" fill="#242824" '
        f'font-size="14" font-weight="600">{escape(title)}</text>',
    ]
    # Baseline.
    parts.append(
        f'<line x1="{PADDING}" y1="{HEIGHT - PADDING}" x2="{WIDTH - PADDING}" '
        f'y2="{HEIGHT - PADDING}" stroke="#ddd3bd"/>'
    )
    for i, (label, value) in enumerate(zip(labels, values, strict=True)):
        bar_h = inner_h * (value / peak)
        x = PADDING + i * slot + (slot - bar_w) / 2
        y = HEIGHT - PADDING - bar_h
        parts.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{bar_h:.1f}" '
            'fill="#237a57" rx="3"/>'
        )
        value_label = f"{value}"
        parts.append(
            f'<text x="{x + bar_w / 2:.1f}" y="{y - 4:.1f}" text-anchor="middle" '
            'fill="#242824" font-size="11">{}</text>'.format(escape(value_label))
        )
        display_label = str(label)
        if len(display_label) > 10:
            display_label = display_label[:9] + "…"
        parts.append(
            f'<text x="{x + bar_w / 2:.1f}" y="{HEIGHT - PADDING + 14}" text-anchor="middle" '
            'fill="#5c6159" font-size="10">{}</text>'.format(escape(display_label))
        )
    parts.append("</svg>")
    return "".join(parts)

"""Pure-Python SVG captcha generator (no Pillow or native image dependencies)."""

from __future__ import annotations

import html
import secrets

# Exclude visually ambiguous characters (0/O, 1/I/L)
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def generate_captcha_code(length: int = 5) -> str:
    """Generate a cryptographically random uppercase captcha string."""
    safe_len = max(4, min(8, int(length)))
    return "".join(secrets.choice(_ALPHABET) for _ in range(safe_len))


def render_captcha_svg(code: str) -> str:
    """Render a dark-theme-friendly SVG captcha with gentle distortion and noise."""
    width = 200
    height = 60
    rng = secrets.SystemRandom()

    noise_lines: list[str] = []
    for _ in range(6):
        x1 = rng.randint(0, width)
        y1 = rng.randint(0, height)
        cx = rng.randint(20, width - 20)
        cy = rng.randint(5, height - 5)
        x2 = rng.randint(0, width)
        y2 = rng.randint(0, height)
        color = rng.choice(["#3b4252", "#475569", "#52525b", "#64748b"])
        opacity = f"{rng.uniform(0.35, 0.7):.2f}"
        sw = f"{rng.uniform(1.0, 2.0):.1f}"
        noise_lines.append(
            f'<path d="M{x1},{y1} Q{cx},{cy} {x2},{y2}" fill="none" '
            f'stroke="{color}" stroke-width="{sw}" opacity="{opacity}"/>'
        )

    noise_dots: list[str] = []
    for _ in range(38):
        dx = rng.randint(4, width - 4)
        dy = rng.randint(4, height - 4)
        r = f"{rng.uniform(0.8, 1.9):.1f}"
        color = rng.choice(["#475569", "#64748b", "#94a3b8", "#e11d48"])
        opacity = f"{rng.uniform(0.2, 0.55):.2f}"
        noise_dots.append(
            f'<circle cx="{dx}" cy="{dy}" r="{r}" fill="{color}" opacity="{opacity}"/>'
        )

    char_count = max(1, len(code))
    spacing = (width - 36) / char_count
    chars_svg: list[str] = []
    palette = ["#f8fafc", "#e2e8f0", "#fca5a5", "#93c5fd", "#fde68a", "#86efac"]

    for idx, ch in enumerate(code):
        x = 22 + idx * spacing + rng.uniform(-3, 3)
        y = rng.uniform(36, 44)
        angle = rng.randint(-18, 18)
        size = rng.randint(25, 31)
        color = rng.choice(palette)
        escaped = html.escape(ch)
        chars_svg.append(
            f'<text x="{x:.1f}" y="{y:.1f}" fill="{color}" '
            f'font-family="ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace" '
            f'font-size="{size}" font-weight="700" '
            f'transform="rotate({angle} {x:.1f} {y:.1f})">{escaped}</text>'
        )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="Security captcha">'
        f'<rect width="{width}" height="{height}" rx="8" fill="#111318"/>'
        f'<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="7.5" '
        f'fill="none" stroke="#2c3240"/>'
        f'{"".join(noise_lines)}'
        f'{"".join(noise_dots)}'
        f'{"".join(chars_svg)}'
        f"</svg>"
    )

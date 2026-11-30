"""
SpendWise Dynamic Avatar Engine
Provides clean, deterministic initials-based SVG avatars with a modern fintech gradient.
Eliminates outdated gender heuristics and ensures all users have a crisp, branded default avatar.
"""
import urllib.parse


def get_initials(name: str) -> str:
    """Extracts up to 2 uppercase initials from a user's name."""
    parts = [p.strip() for p in (name or '').split() if p.strip()]
    if not parts:
        return "SW"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def get_avatar_for_user(name: str, email: str = "") -> str:
    """
    Generates a deterministic initials-based SVG avatar with a sleek dark fintech gradient.
    Works as a standalone SVG data URI directly compatible with <img> src.
    """
    initials = get_initials(name)

    # Use hash of name+email to select a complimentary gradient accent
    palette = [
        ("#f97316", "#ea580c"),  # Brand Orange
        ("#3b82f6", "#1d4ed8"),  # Royal Blue
        ("#10b981", "#047857"),  # Emerald Green
        ("#8b5cf6", "#6d28d9"),  # Purple Violet
        ("#ec4899", "#be185d"),  # Rose Pink
        ("#06b6d4", "#0e7490"),  # Cyan
    ]
    key = (name or "") + (email or "")
    idx = sum(ord(c) for c in key) % len(palette) if key else 0
    color_start, color_end = palette[idx]

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="100" height="100">
  <defs>
    <linearGradient id="avGrad_{idx}" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{color_start}"/>
      <stop offset="100%" stop-color="{color_end}"/>
    </linearGradient>
  </defs>
  <circle cx="50" cy="50" r="50" fill="url(#avGrad_{idx})"/>
  <text x="50" y="54" font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif" font-size="38" font-weight="800" fill="#ffffff" text-anchor="middle" dominant-baseline="middle" letter-spacing="1">{initials}</text>
</svg>'''

    return f"data:image/svg+xml;utf8,{urllib.parse.quote(svg)}"

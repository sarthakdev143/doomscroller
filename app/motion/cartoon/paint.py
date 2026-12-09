"""Vector drawing in the house style: flat colour, one soft shade on the side away from a top-left light, and an
outline of even weight in a darker tone of the fill (not black), as in Infographics Show-style characters."""
from __future__ import annotations

import skia

LINE = 6.0  # outline width in character units (a 1000-unit tall character): one weight for every part
SHADE = (7.0, 9.0)  # how far the lit fill is pulled up-left over the shade: the shade's crescent width


def rgb(hexstr: str, alpha: float = 1.0) -> int:
    h = hexstr.lstrip("#")
    return skia.Color(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(alpha * 255))


def tone(color: int, k: float, alpha: float | None = None) -> int:
    """``color`` scaled by ``k`` (below 1 darker, above 1 lighter towards white)."""
    r, g, b, a = skia.ColorGetR(color), skia.ColorGetG(color), skia.ColorGetB(color), skia.ColorGetA(color)
    if k <= 1:
        r, g, b = (int(c * k) for c in (r, g, b))
    else:
        r, g, b = (int(c + (255 - c) * (k - 1)) for c in (r, g, b))
    return skia.Color(r, g, b, a if alpha is None else int(alpha * 255))


def smooth(points, closed: bool = True, tension: float = 1.0) -> skia.Path:
    """A smooth curve through ``points`` (Catmull-Rom as cubic Beziers): organic cartoon shapes from a few points."""
    p = skia.Path()
    pts = list(points)
    n = len(pts)
    p.moveTo(*pts[0])
    last = n if closed else n - 1
    for i in range(last):
        p0, p1, p2, p3 = pts[i - 1 if closed or i else 0], pts[i], pts[(i + 1) % n], pts[(i + 2) % n if closed else min(i + 2, n - 1)]
        c1 = (p1[0] + (p2[0] - p0[0]) * tension / 6, p1[1] + (p2[1] - p0[1]) * tension / 6)
        c2 = (p2[0] - (p3[0] - p1[0]) * tension / 6, p2[1] - (p3[1] - p1[1]) * tension / 6)
        p.cubicTo(*c1, *c2, *p2)
    if closed:
        p.close()
    return p


def oval(cx: float, cy: float, rx: float, ry: float) -> skia.Path:
    p = skia.Path()
    p.addOval(skia.Rect.MakeLTRB(cx - rx, cy - ry, cx + rx, cy + ry))
    return p


def rrect(l: float, t: float, r: float, b: float, rad: float) -> skia.Path:
    p = skia.Path()
    p.addRRect(skia.RRect.MakeRectXY(skia.Rect.MakeLTRB(l, t, r, b), rad, rad))
    return p


def fill(canvas: skia.Canvas, path: skia.Path, color: int, blur: float = 0.0) -> None:
    paint = skia.Paint(AntiAlias=True, Color=color)
    if blur:
        paint.setMaskFilter(skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle, blur))
    canvas.drawPath(path, paint)


def stroke(canvas: skia.Canvas, path: skia.Path, color: int, width: float = LINE, round_caps: bool = True) -> None:
    paint = skia.Paint(AntiAlias=True, Color=color, Style=skia.Paint.kStroke_Style, StrokeWidth=width)
    if round_caps:
        paint.setStrokeCap(skia.Paint.kRound_Cap)
        paint.setStrokeJoin(skia.Paint.kRound_Join)
    canvas.drawPath(path, paint)


XRAY = None  # (fill, outline) while the scene draws a cartoon x-ray frame: every shape becomes a silhouette
RIM = (5.0, 6.0)  # the rim light's width on the top-left edge


def shape(canvas: skia.Canvas, path: skia.Path, color: int, shade: float = 0.82, line: float = LINE,
          line_tone: float = 0.55, soft: float = 3.0) -> None:
    """One part in the house style: the shade colour over the whole shape, the lit fill on top pulled up-left (so a
    soft crescent of shade stays on the lower right); on outlined parts a soft top-to-base gradient (volume) and a
    thin rim of light along the top-left edge; then the outline in a darker tone of the fill."""
    if XRAY:
        fill(canvas, path, XRAY[0])
        if line:
            stroke(canvas, path, XRAY[1], line)
        return
    if shade < 1:
        fill(canvas, path, tone(color, shade))
        canvas.save()
        canvas.clipPath(path, doAntiAlias=True)
        lit = skia.Path(path)
        lit.offset(-SHADE[0], -SHADE[1])
        fill(canvas, lit, color, soft)
        canvas.restore()
    else:
        fill(canvas, path, color)
    if line:  # volume: light falling off from the top of the part to a soft dark at its base
        b = path.getBounds()
        grad = skia.Paint(AntiAlias=True)
        grad.setShader(skia.GradientShader.MakeLinear(
            [skia.Point(0, b.top()), skia.Point(0, b.bottom())],
            [skia.Color(255, 255, 255, 34), skia.Color(255, 255, 255, 0), skia.Color(20, 10, 30, 40)], [0.0, 0.45, 1.0]))
        canvas.save()
        canvas.clipPath(path, doAntiAlias=True)
        canvas.drawPath(path, grad)
        canvas.restore()
        inner = skia.Path(path)
        inner.offset(*RIM)
        rim = skia.Op(path, inner, skia.PathOp.kDifference_PathOp)
        if rim is not None:
            canvas.save()
            canvas.clipPath(path, doAntiAlias=True)
            fill(canvas, rim, tone(color, 1.28, alpha=0.75), 1.5)
            canvas.restore()
        stroke(canvas, path, tone(color, line_tone), line)

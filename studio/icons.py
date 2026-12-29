"""Small outline icons drawn in code, so that the application carries no image files."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF

from studio import theme


SIZE = 48


def polygon(*points):
    return QPolygonF([QPointF(x, y) for x, y in points])


def draw(painter, name, color):
    """Draw one icon on a 24 by 24 canvas."""
    pen = QPen(QColor(color), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    def lines(*points):
        painter.drawPolyline(polygon(*points))

    def fill(*points):
        painter.setBrush(QColor(color))
        painter.drawPolygon(polygon(*points))
        painter.setBrush(Qt.BrushStyle.NoBrush)

    if name == 'open':
        lines((3, 18), (3, 5), (9, 5), (11, 8), (19, 8), (19, 11))
        lines((3, 18), (6, 11), (22, 11), (19, 18), (3, 18))
    elif name == 'new':
        lines((13, 3), (5, 3), (5, 21), (19, 21), (19, 9), (13, 3), (13, 9), (19, 9))
        lines((12, 12), (12, 18))
        lines((9, 15), (15, 15))
    elif name == 'log':
        lines((2, 12), (6, 12), (8, 5), (12, 19), (15, 8), (17, 12), (22, 12))
    elif name == 'run':
        fill((7, 4), (20, 12), (7, 20))
    elif name == 'pause':
        painter.setBrush(QColor(color))
        for left in (7, 14):
            painter.drawRoundedRect(QRectF(left, 5, 3.5, 14), 1, 1)
    elif name == 'debug':
        painter.setBrush(QColor(color))
        painter.drawEllipse(QPointF(7, 12), 3.5, 3.5)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        lines((14, 6), (21, 6))
        lines((14, 12), (21, 12))
        lines((14, 18), (21, 18))
    elif name == 'stop':
        painter.setBrush(QColor(color))
        painter.drawRoundedRect(QRectF(6, 6, 12, 12), 1.5, 1.5)
    elif name == 'save':
        lines((4, 4), (17, 4), (20, 7), (20, 20), (4, 20), (4, 4))
        lines((8, 4), (8, 9), (15, 9), (15, 4))
        lines((7, 20), (7, 14), (17, 14), (17, 20))
    elif name == 'compare':
        lines((4, 8), (19, 8))
        lines((15, 4), (19, 8), (15, 12))
        lines((20, 16), (5, 16))
        lines((9, 12), (5, 16), (9, 20))
    elif name == 'export':
        lines((5, 11), (5, 20), (19, 20), (19, 11))
        lines((12, 15), (12, 3))
        lines((7, 8), (12, 3), (17, 8))
    elif name == 'settings':
        for y, knob in ((6, 15), (12, 8), (18, 13)):
            lines((4, y), (20, y))
            painter.setBrush(theme.qcolor('window'))
            painter.drawEllipse(QPointF(knob, y), 2.6, 2.6)
            painter.setBrush(Qt.BrushStyle.NoBrush)
    elif name == 'more':
        painter.setBrush(QColor(color))
        for x in (5, 12, 19):
            painter.drawEllipse(QPointF(x, 12), 1.6, 1.6)
        painter.setBrush(Qt.BrushStyle.NoBrush)
    elif name == 'search':
        painter.drawEllipse(QPointF(10.5, 10.5), 6.5, 6.5)
        lines((15.5, 15.5), (21, 21))
    elif name == 'help':
        painter.drawEllipse(QPointF(12, 12), 9, 9)
        path = QPainterPath(QPointF(9, 9.5))
        path.cubicTo(9, 5.5, 15.5, 5.5, 15, 9.5)
        path.cubicTo(14.8, 11.8, 12, 11.5, 12, 14)
        painter.drawPath(path)
        painter.drawPoint(QPointF(12, 17.3))
    elif name == 'ok':
        painter.drawEllipse(QPointF(12, 12), 10, 10)
        lines((7, 12.5), (10.5, 16), (17, 8.5))
    elif name == 'bad':
        painter.drawEllipse(QPointF(12, 12), 10, 10)
        lines((8, 8), (16, 16))
        lines((16, 8), (8, 16))
    elif name == 'unchecked':
        lines((12, 2.5), (22, 20.5), (2, 20.5), (12, 2.5))
        lines((12, 9), (12, 14))
        painter.drawPoint(QPointF(12, 17.3))
    elif name == 'outdated':
        painter.drawEllipse(QPointF(12, 12), 10, 10)
        lines((12, 6), (12, 12), (16, 14.5))
    elif name == 'idle':
        painter.drawEllipse(QPointF(12, 12), 10, 10)
        lines((8, 12), (16, 12))
    elif name == 'running':
        painter.drawArc(QRectF(3, 3, 18, 18), 30 * 16, 290 * 16)
        fill((17, 2), (21, 8), (14, 8))
    elif name == 'mismatch':
        painter.setBrush(QColor(color))
        painter.drawEllipse(QPointF(12, 12), 8, 8)
        painter.setPen(QPen(theme.qcolor('base'), 2.4))
        lines((9, 9), (15, 15))
        lines((15, 9), (9, 15))
    elif name == 'change':
        fill((12, 3), (22, 20), (2, 20))
    # Parts of the controls, which the style sheet shows very small.
    elif name in ('down', 'right', 'left', 'check', 'dash'):
        painter.setPen(QPen(QColor(color), 3.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        lines(*{'down': ((5, 9), (12, 16), (19, 9)), 'right': ((9, 5), (16, 12), (9, 19)), 'left': ((15, 5), (8, 12), (15, 19)),
                'check': ((5, 12.5), (10, 17.5), (19, 7)), 'dash': ((6, 12), (18, 12))}[name])


def pixmap(name, role='accent', size=SIZE):
    """role is the name of a color of the theme."""
    image = QPixmap(size, size)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 24, size / 24)
    draw(painter, name, theme.color(role))
    painter.end()
    return image


def icon(name, role='accent'):
    result = QIcon()
    result.addPixmap(pixmap(name, role))
    result.addPixmap(pixmap(name, 'disabled'), QIcon.Mode.Disabled)
    return result


def set_icon(target, name, role='accent'):
    """Give an action or a button an icon that renew_icons draws again after the theme changed."""
    target.setProperty('iconName', name)
    target.setProperty('iconRole', role)
    target.setIcon(icon(name, role))
    return target


def renew_icons(targets):
    for target in targets:
        if target.property('iconName'):
            target.setIcon(icon(target.property('iconName'), target.property('iconRole')))

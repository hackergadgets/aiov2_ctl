"""
Tab bars whose tabs overlap like folder tabs. Each tab's flared foot sits over the tab to its right, so the tabs look
as if each one is tucked under the one before it. Qt paints tabs left to right, which puts the neighbour over the foot,
so these paint the unselected tabs right to left and the selected tab last.

The tabs and the pane under them are one sheet of glass over the window's background, never two stacked:
  * the tab shapes are drawn solid into one off-screen layer and that layer is laid down once at the glass opacity,
    so a foot lying over its neighbour is not twice as solid as the rest of the tab;
  * no tab overlaps the pane (see style.py), and the pane's top border is left out under the selected tab, so the
    open tab and the pane are the same colour and opacity right through the join, with no line between them.
"""
try:
    from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt
    from PyQt6.QtGui import QColor, QGuiApplication, QMouseEvent, QPainter, QPalette, QPixmap, QRegion
    from PyQt6.QtWidgets import (QStyle, QStyleOptionTab, QStyleOptionTabWidgetFrame, QStylePainter, QTabBar,
                                 QTabWidget, QToolButton)
except ImportError:                      # the geometry below is testable without Qt
    QTabBar = QTabWidget = object

from . import clicks
from .skin import BORDER, GLASS_ALPHA

OVERLAP = 4          # how far a top level tab is drawn past its own box, over its neighbour (style.py's -4px margin)
WALL_LEFT = 2        # the selected tab's left wall at its bottom row, in pixels (see skin.tab_art)
WALL_RIGHT = 3       # and the wall of its foot on the right
DRAG_START = 12      # a press has to move this many pixels before it is a drag and not a tap on a tab
DRAG_STEP = 70       # and then every this many pixels of drag scrolls the bar by one tab


def glass_opacity(high_contrast):
    """How solid the tab shapes are laid down: the app's glass, or fully solid in high contrast."""
    return 1.0 if high_contrast else GLASS_ALPHA / 255


def paint_order(count, current):
    """The order to draw tab indexes in: unselected from the right to the left, then the selected one on top."""
    return [i for i in reversed(range(count)) if i != current] + ([current] if 0 <= current < count else [])


def seam_span(left, right, lo, hi, overlap=OVERLAP, wall_left=WALL_LEFT, wall_right=WALL_RIGHT):
    """(x, width) of the stretch of the pane's top border to leave out under the selected tab, so the two join with
    no line: the inside of the tab between its two walls. `left` and `right` are the tab's own first and last pixel
    columns, `lo` and `hi` the tab bar's (a tab scrolled partly out of view only opens what can be seen). None when
    nothing of it shows."""
    a = max(left + wall_left, lo)
    b = min(right + overlap - wall_right, hi)
    return (a, b - a + 1) if b >= a else None


def drag_steps(dx, step=DRAG_STEP):
    """How many tabs a drag of `dx` pixels scrolls the bar by: one for every `step` pixels. Dragging the tabs to the
    left (dx below zero) brings later tabs in, so that is the positive direction."""
    return int(-dx / step)


def reanchor(x, done, step=DRAG_STEP):
    """Where a drag would have had to start for the pointer at `x` to have scrolled exactly `done` tabs. Used when
    the bar runs out of tabs mid-drag, so dragging back the other way answers at once."""
    return x + done * step


def tab_zone(width, arrow_w):
    """(first, last) pixel column the tabs may be drawn in when the bar is `width` wide and has a scroll arrow
    `arrow_w` wide at each end: the tabs never go under an arrow."""
    return arrow_w, max(arrow_w, width - arrow_w - 1)


def arrow_cells(direction):
    """[(x, y, w, h)] in grid cells for a pixel arrow head pointing "left" or "right": 4 cells wide, 7 tall."""
    cols = [(c, 3 - c, 1, 2 * c + 1) for c in range(4)]
    return cols if direction == "left" else [(3 - x, y, w, h) for x, y, w, h in cols]


ARROW_UNIT = 3       # screen pixels per cell of the arrow head


class FolderTabBar(QTabBar):
    """Too many tabs to fit: a scroll arrow sits at each end of the bar (Qt puts both at the right), each drawn as
    a small tab of its own in space kept for it, so no tab is ever under an arrow; and the tabs can be dragged
    sideways.

    Qt only knows how to keep room for both arrows at the right hand end. So the tabs are drawn, and the pointer
    is read, one arrow's width to the right of where Qt thinks they are: the room Qt keeps on the right is then
    split evenly between the two ends."""

    def __init__(self, *args):
        super().__init__(*args)
        self._press, self._dragging, self._done = None, False, 0
        self._hover = -1
        self._main_strip = False
        self._reorder = False                            # right-drag reordering, off unless a bar turns it on
        self._rpress, self._rfrom, self._rdrop, self._rdragging = None, -1, -1, False
        self.currentChanged.connect(lambda _=0: self.update())

    def wheelEvent(self, event):
        # Scroll the visible strip with its own arrows, preserving the selected page.
        pixels = event.pixelDelta()
        angles = event.angleDelta()
        if self.inset():
            delta = pixels.x() or pixels.y() or angles.x() or angles.y()
            if delta:
                self._wheel_distance = getattr(self, "_wheel_distance", 0) + delta
                step = DRAG_STEP if not pixels.isNull() else 120
                left, right = self.scrollers()
                while abs(self._wheel_distance) >= step:
                    forward = self._wheel_distance < 0
                    arrow = right if forward else left
                    self._wheel_distance += step if forward else -step
                    if arrow is not None and arrow.isEnabled():
                        arrow.click()
            event.accept()
        else:
            event.accept()  # All tabs fit; scrolling still must not select a different tab.

    def enable_reorder(self, on=True):
        """Allow the tabs to be reordered by dragging them with the RIGHT button (the left-drag reorder from
        setMovable stays). Only the main window's top bar turns this on; the settings sub-tabs leave it off."""
        # Only the main strip calls this. Kit layouts disable reordering but can still open a tab.
        self._main_strip = True
        if on and not self._reorder:
            QGuiApplication.instance().screenAdded.connect(self._cancel_screen_drag)
            QGuiApplication.instance().screenRemoved.connect(self._cancel_screen_drag)
        elif not on and self._reorder:
            QGuiApplication.instance().screenAdded.disconnect(self._cancel_screen_drag)
            QGuiApplication.instance().screenRemoved.disconnect(self._cancel_screen_drag)
            self._cancel_screen_drag()
        self._reorder = bool(on)

    def _cancel_screen_drag(self, *_):
        # A cancelled drag must not turn into a context click.
        if self._rpress is not None:
            self._rscreen = None
            self._rdrop = None
            self.update()

    def end_right_drag(self, global_pos=None):
        """Consume a reorder or cancellation. Leave an ordinary click available for the tab menu."""
        if self._rpress is None:
            return False
        dragged, frm, drop = self._rdragging, self._rfrom, self._rdrop
        screen = QGuiApplication.screenAt(global_pos) if global_pos is not None else self._rscreen
        cancelled = self._rscreen is None or (screen is not self._rscreen and (dragged or screen is not None))
        self._rscreen = None
        self._rpress, self._rfrom, self._rdrop, self._rdragging = None, -1, -1, False
        self.update()
        if cancelled or (dragged and drop is None):
            return True
        if dragged and 0 <= frm < self.count() and drop is not None:
            dest = drop - 1 if drop > frm else drop       # insertion index -> index once the tab is lifted out
            if dest != frm and 0 <= dest < self.count():
                self.moveTab(frm, dest)                    # emits tabMoved -> the window saves the order (#158)
            return True
        return False

    def _menu_order(self):
        return tuple(self.tabText(i) for i in range(self.count()))

    def _can_move(self):
        # The active kit layout has its own editor. Ordinary moves there are immediately reverted.
        return self._reorder and getattr(self.window(), "kit_mode", "off") == "off"

    def menu_target_at(self, pos):
        """Target the painted tab under the pointer, without selecting it when the menu opens."""
        self._menu_tab = None
        lo, hi = self.zone()
        if not self._main_strip or not lo <= pos.x() <= hi:
            return None
        index = self.tabAt(pos - QPoint(self.inset(), 0))
        if index < 0 or not self.isTabEnabled(index) or not self.isTabVisible(index):
            return None
        move = self._can_move()
        if index == self.currentIndex() and (not move or self.count() < 2):
            return None
        self._menu_tab = index, self._menu_order()
        return "main_tab", {"open": index != self.currentIndex(),
                            "left": move and index > 0, "right": move and index + 1 < self.count()}

    def menu_do(self, item_id):
        target = getattr(self, "_menu_tab", None)
        self._menu_tab = None
        if not target or not self._main_strip:
            return
        index, order = target
        # A rail or mode change can rebuild the strip while the menu is open.
        if self._menu_order() != order or not self.isTabEnabled(index) or not self.isTabVisible(index):
            return
        if item_id == "open":
            self.setCurrentIndex(index)
        elif self._can_move() and item_id in ("left", "right"):
            dest = index + (-1 if item_id == "left" else 1)
            if 0 <= dest < self.count():
                self.moveTab(index, dest)

    def inset(self):
        """How far right of Qt's own positions the tabs are drawn: the left arrow's width, or 0 if they all fit."""
        left, _ = self.scrollers()
        return left.width() if left is not None and left.isVisibleTo(self) else 0

    def zone(self):
        """(first, last) pixel column of the bar the tabs are drawn in."""
        return tab_zone(self.width(), self.inset()) if self.inset() else (0, self.width() - 1)

    def shifted(self, event):
        """The same mouse event, where Qt expects it."""
        pos = event.position() - QPointF(self.inset(), 0)
        return QMouseEvent(event.type(), pos, event.globalPosition(), event.button(), event.buttons(),
                           event.modifiers())

    def scrollers(self):
        """Qt's own (left, right) scroll buttons; either may be None."""
        left = right = None
        for button in self.findChildren(QToolButton):
            if button.arrowType() == Qt.ArrowType.LeftArrow:
                left = button
            elif button.arrowType() == Qt.ArrowType.RightArrow:
                right = button
        return left, right

    def overflowing(self):
        return any(b is not None and b.isVisibleTo(self) for b in self.scrollers())

    def place_scrollers(self):
        """Qt lays both arrows out at the right hand end. Move the left one to the left hand end."""
        left, right = self.scrollers()
        for button in (left, right):
            if button is not None:
                button.installEventFilter(self)
        if left is not None and left.x() != 0:
            left.move(0, left.y())
            left.raise_()

    def eventFilter(self, obj, event):
        if isinstance(obj, QToolButton):
            if event.type() == QEvent.Type.Paint:
                return True                              # the bar draws the arrows itself, as tabs (paintEvent)
            if event.type() in (QEvent.Type.Enter, QEvent.Type.Leave):
                # the pointer is already marked as in (or out of) the arrow: repaint it only if that shows
                state = self.arrow_state(obj)
                if obj.property("folderArrowState") != state:
                    obj.setProperty("folderArrowState", state)
                    self.update_arrow(obj)
            elif event.type() in (QEvent.Type.EnabledChange, QEvent.Type.MouseButtonPress,
                                  QEvent.Type.MouseButtonRelease):
                obj.setProperty("folderArrowState", None)          # changes after this filter: compare afresh later
                self.update_arrow(obj)
        return super().eventFilter(obj, event)

    def tabLayoutChange(self):
        super().tabLayoutChange()
        self.place_scrollers()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.place_scrollers()

    def showEvent(self, event):
        super().showEvent(event)
        self.place_scrollers()

    # ---- dragging the tabs sideways. Only when they do not all fit; otherwise a press works as Qt has it.
    def mousePressEvent(self, event):
        if self._reorder and event.button() == Qt.MouseButton.RightButton and self.count() > 1:
            pt = (self.shifted(event) if self.inset() else event).position().toPoint()
            self._rscreen = QGuiApplication.screenAt(event.globalPosition().toPoint()) or self.screen()
            self._rpress, self._rfrom, self._rdrop, self._rdragging = event.position(), \
                self.tabAt(pt), self.tabAt(pt), False
            event.accept()                               # the window distinguishes a menu from a reorder
            return
        if event.button() == Qt.MouseButton.LeftButton and self.overflowing():
            self._press, self._dragging, self._done = event.position().x(), False, 0
            event.accept()                               # the tab is picked on release, if this was not a drag
            return
        super().mousePressEvent(event)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._hover = -1                                 # the repaint is event()'s, of the tab that was hovered

    def mouseMoveEvent(self, event):
        if self._rpress is not None:
            x = event.position().x()
            delta = event.position() - self._rpress
            if not self._rdragging and max(abs(delta.x()), abs(delta.y())) >= DRAG_START:
                self._rdragging = True
            if self._rdragging:
                inset = self.inset()
                centers = [self.tabRect(i).center().x() + inset for i in range(self.count())]
                # A vertical drag or a pointer on another screen has no local insertion point.
                local = self._rscreen is not None and QGuiApplication.screenAt(
                    event.globalPosition().toPoint()) is self._rscreen
                self._rdrop = clicks.drop_index(centers, x) if local and abs(delta.x()) >= DRAG_START else None
                self.update()
            event.accept()
            return
        if self._press is None:
            if not self.inset():
                return super().mouseMoveEvent(event)
            moved = self.shifted(event)
            super().mouseMoveEvent(moved)
            self._hover = self.tabAt(moved.position().toPoint())     # its repaint, in the real place, is event()'s
            return
        x = event.position().x()
        if not self._dragging and abs(x - self._press) >= DRAG_START:
            self._dragging = True
        if not self._dragging:
            return
        want = drag_steps(x - self._press)
        left, right = self.scrollers()
        while self._done != want:
            forward = want > self._done
            button = right if forward else left
            if button is None or not button.isEnabled():     # at the end of the tabs
                self._press = reanchor(x, self._done)
                break
            button.click()
            self._done += 1 if forward else -1

    def mouseReleaseEvent(self, event):
        if self._press is None:
            return super().mouseReleaseEvent(event)
        dragged, self._press, self._dragging = self._dragging, None, False
        if not dragged and event.button() == Qt.MouseButton.LeftButton:
            lo, hi = self.zone()
            i = self.tabAt(self.shifted(event).position().toPoint()) if lo <= event.position().x() <= hi else -1
            if i >= 0 and self.isTabEnabled(i):
                self.setCurrentIndex(i)

    def arrow_tabs(self):
        """[(button, direction, QRect)] for the arrows that are showing, right one first (it is drawn first, so the
        tabs and then the left arrow's foot lie over what is to their right, as every tab's does)."""
        left, right = self.scrollers()
        out = []
        if right is not None and right.isVisibleTo(self):
            out.append((right, "right", QRect(right.x(), 0, right.width() - OVERLAP, self.height())))
        if left is not None and left.isVisibleTo(self):
            out.append((left, "left", QRect(left.x(), 0, left.width() - OVERLAP, self.height())))
        return out

    def arrow_option(self, button, rect):
        opt = QStyleOptionTab()
        opt.initFrom(self)
        opt.rect = rect
        opt.shape = self.shape()
        opt.state = QStyle.StateFlag.State_None
        if button.isEnabled():
            opt.state |= QStyle.StateFlag.State_Enabled
            if button.underMouse():
                opt.state |= QStyle.StateFlag.State_MouseOver
        return opt

    def arrow_colour(self, button):
        """The arrow head: as a tab's words, brighter under the pointer, faint when there is nowhere to scroll."""
        from . import style
        dark = self.palette().color(QPalette.ColorRole.Window).lightness() < 128
        tok = style.TOKENS["dark" if dark else "light"]
        if not button.isEnabled():
            return QColor(tok["border"])
        return QColor(tok["accent"] if button.isDown() else tok["text"] if button.underMouse() else tok["muted"])

    def tab_area(self, i):
        """Where tab `i` is really drawn on the bar, its foot and its neighbour's foot over it included."""
        return self.tabRect(i).translated(self.inset(), 0).adjusted(-2 * OVERLAP, 0, 2 * OVERLAP, 0)

    def hovered(self):
        """The tabs Qt would draw as under the pointer just now."""
        opt, out = QStyleOptionTab(), set()
        for i in range(self.count()):
            self.initStyleOption(opt, i)
            if opt.state & QStyle.StateFlag.State_MouseOver:
                out.add(i)
        return out

    def event(self, event):
        # Qt repaints a tab whose hover changed where it thinks the tab is; with the tabs shifted right of that, also
        # repaint where it really is. Only those tabs, never the whole bar.
        if event.type() in (QEvent.Type.HoverEnter, QEvent.Type.HoverMove, QEvent.Type.HoverLeave,
                            QEvent.Type.Enter, QEvent.Type.Leave) and self.inset():
            before = self.hovered()
            done = super().event(event)
            changed = before ^ self.hovered()
            if changed:
                region = QRegion()
                for i in changed:
                    region += self.tab_area(i)
                self.update(region)
            return done
        return super().event(event)

    def arrow_state(self, button):
        """What an arrow is drawn from: whether it can scroll, is under the pointer, is held down."""
        on = button.isEnabled()
        return on, on and button.underMouse(), button.isDown()

    def update_arrow(self, button):
        self.update(button.geometry().adjusted(-2 * OVERLAP, 0, 2 * OVERLAP, 0))

    def paintEvent(self, event):
        order = paint_order(self.count(), self.currentIndex())
        arrows = self.arrow_tabs()
        inset = self.inset()
        lo, hi = self.zone()
        tabs_clip = QRect(0, 0, hi - lo + 1, self.height())           # in the tabs' own (shifted) coordinates
        dirty = event.rect()
        ratio = self.devicePixelRatioF()
        size = (max(1, int(self.width() * ratio)), max(1, int(self.height() * ratio)), ratio)
        if getattr(self, "_layer", None) is None or self._layer[0] != size:     # kept from paint to paint
            layer = QPixmap(size[0], size[1])
            layer.setDevicePixelRatio(ratio)
            self._layer = (size, layer)
        layer = self._layer[1]
        order = [i for i in order if self.tab_area(i).intersects(dirty)]       # the rest are clipped away anyway
        opt = QStyleOptionTab()
        shapes = QStylePainter(layer, self)
        shapes.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        shapes.fillRect(dirty, Qt.GlobalColor.transparent)                    # only the part about to be shown
        shapes.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        shapes.setClipRect(dirty)
        for button, direction, rect in arrows:
            if direction == "right":
                shapes.drawControl(QStyle.ControlElement.CE_TabBarTabShape, self.arrow_option(button, rect))
        shapes.save()
        shapes.translate(inset, 0)
        shapes.setClipRect(tabs_clip, Qt.ClipOperation.IntersectClip)
        for i in order:
            self.initStyleOption(opt, i)
            shapes.drawControl(QStyle.ControlElement.CE_TabBarTabShape, opt)
        shapes.restore()
        for button, direction, rect in arrows:
            if direction == "left":
                shapes.drawControl(QStyle.ControlElement.CE_TabBarTabShape, self.arrow_option(button, rect))
        shapes.end()
        painter = QStylePainter(self)
        try:
            from . import style
            painter.setOpacity(glass_opacity(style.HIGH_CONTRAST))
        except Exception:
            painter.setOpacity(GLASS_ALPHA / 255)
        painter.drawPixmap(QRectF(dirty), layer, QRectF(dirty.x() * ratio, dirty.y() * ratio,
                                                       dirty.width() * ratio, dirty.height() * ratio))
        painter.setOpacity(1.0)
        painter.save()
        painter.translate(inset, 0)
        painter.setClipRect(tabs_clip)
        for i in order:                                  # icons and words are not glass: full strength, on top
            self.initStyleOption(opt, i)
            painter.drawControl(QStyle.ControlElement.CE_TabBarTabLabel, opt)
        painter.restore()
        u = ARROW_UNIT
        for button, direction, rect in arrows:
            colour = self.arrow_colour(button)
            body = rect.width() + OVERLAP - 7                         # the tab's body, without its foot
            x0 = rect.x() + (body - 4 * u) // 2
            y0 = 6 + (rect.height() - 6 - 7 * u) // 2                 # tabs that are not open start 6px down
            for cx, cy, w, h in arrow_cells(direction):
                painter.fillRect(x0 + cx * u, y0 + cy * u, w * u, h * u, colour)
        painter.end()
        if self._rdragging and self._rdrop is not None and self.count():
            inset = self.inset()
            drop = max(0, min(self._rdrop, self.count()))
            if drop < self.count():
                ix = self.tabRect(drop).left() + inset
            else:
                ix = self.tabRect(self.count() - 1).right() + inset + OVERLAP
            from . import style
            dark = self.palette().color(QPalette.ColorRole.Window).lightness() < 128
            dcol = QColor(style.TOKENS["dark" if dark else "light"]["accent"])
            marker = QStylePainter(self)
            marker.fillRect(QRect(ix - 1, 2, 3, self.height() - 4), dcol)
            marker.end()
        owner = self.parent()
        if isinstance(owner, FolderTabWidget):
            owner.seam_moved()


class FolderTabWidget(QTabWidget):
    def __init__(self, *args):
        super().__init__(*args)
        self.setTabBar(FolderTabBar())
        self._seam = None
        self._frame = None                               # (key, QPixmap): the pane as last drawn (paintEvent)

    def pane_rect(self):
        opt = QStyleOptionTabWidgetFrame()
        self.initStyleOption(opt)
        return opt, self.style().subElementRect(QStyle.SubElement.SE_TabWidgetTabPane, opt, self)

    def seam_rect(self, pane):
        """The piece of the pane's top border that lies under the selected tab, or None."""
        bar = self.tabBar()
        i = bar.currentIndex()
        if i < 0 or not bar.isVisible() or self.tabPosition() != QTabWidget.TabPosition.North:
            return None
        tab = bar.tabRect(i).translated(bar.pos()).translated(bar.inset(), 0)
        lo, hi = bar.zone()
        span = seam_span(tab.left(), tab.right(), bar.x() + lo, bar.x() + hi)
        return QRect(span[0], pane.top(), span[1], BORDER) if span else None

    def seam_moved(self):
        """The tab bar has just drawn itself: if the selected tab is somewhere new, the pane's edge follows it."""
        if self.seam_rect(self.pane_rect()[1]) != self._seam:
            self.update()

    def event(self, event):
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange, QEvent.Type.FontChange,
                            QEvent.Type.LayoutDirectionChange, QEvent.Type.Polish):
            self._frame = None                           # the look, palette or font moved: draw the pane afresh
        return super().event(event)

    def frame_key(self, opt, pane):
        """Everything the pane's image depends on, bar which tab is open (the seam under it is cut in when the
        image is laid down). The app's look and theme reach the pane through its style sheet and palette (a
        StyleChange or PaletteChange drops the cache) and through style.py's switches, part of the key as well."""
        try:
            from . import style
            look = (style.HIGH_CONTRAST, style.SPECTRAL, style.DEPTH_CONTROLS, style._MODE)
        except Exception:
            look = None
        r = lambda q: (q.x(), q.y(), q.width(), q.height())
        return (self.width(), self.height(), r(pane), self.devicePixelRatioF(), look, self.palette().cacheKey(),
                opt.state.value, r(opt.tabBarRect), opt.tabBarSize.width(), opt.tabBarSize.height())

    def frame_image(self, opt, rect):
        """The pane's frame drawn at `rect` onto a see-through pixmap the size of the widget."""
        ratio = self.devicePixelRatioF()
        pix = QPixmap(max(1, int(self.width() * ratio)), max(1, int(self.height() * ratio)))
        pix.setDevicePixelRatio(ratio)
        pix.fill(Qt.GlobalColor.transparent)
        opt.rect = rect
        sp = QStylePainter(pix, self)
        sp.drawPrimitive(QStyle.PrimitiveElement.PE_FrameTabWidget, opt)
        sp.end()
        return pix

    def paint_frame(self, p, opt, pane, gap):
        """Draw the pane, with its top border left out under the open tab, onto painter `p`."""
        if gap is None:
            p.drawPrimitive(QStyle.PrimitiveElement.PE_FrameTabWidget, opt)
            return
        p.setClipRegion(QRegion(self.rect()) - QRegion(gap))
        p.drawPrimitive(QStyle.PrimitiveElement.PE_FrameTabWidget, opt)
        # under the open tab: the same pane image a border's width higher, so its fill lands where the line was
        p.setClipRect(gap)
        opt.rect = pane.adjusted(0, -BORDER, 0, 0)
        p.drawPrimitive(QStyle.PrimitiveElement.PE_FrameTabWidget, opt)

    def paintEvent(self, event):
        if self.documentMode():
            return super().paintEvent(event)
        opt, pane = self.pane_rect()
        opt.rect = pane
        gap = self._seam = self.seam_rect(pane)
        key = self.frame_key(opt, pane)
        if self._frame is None or self._frame[0] != key:
            self._frame = [key, self.frame_image(opt, pane), None]
        r = event.rect()
        p = QStylePainter(self)

        def blit(pix, area):
            ratio = pix.devicePixelRatio()
            p.drawPixmap(QRectF(area), pix,
                         QRectF(area.x() * ratio, area.y() * ratio, area.width() * ratio, area.height() * ratio))

        if gap is None or not gap.intersects(r):
            blit(self._frame[1], r)
        else:
            p.setClipRegion(QRegion(r) - QRegion(gap))
            blit(self._frame[1], r)
            # under the open tab: the same pane image a border's width higher, so its fill lands where the line was
            if self._frame[2] is None:
                self._frame[2] = self.frame_image(opt, pane.adjusted(0, -BORDER, 0, 0))
            p.setClipping(False)
            blit(self._frame[2], gap.intersected(r))
        p.end()

    def paint_uncached(self, p):
        """The pane drawn straight onto `p`, as it was before the cache (kept for tests)."""
        opt, pane = self.pane_rect()
        opt.rect = pane
        self.paint_frame(p, opt, pane, self.seam_rect(pane))

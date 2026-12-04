"""Native Antigravity usage popup for GNOME."""

from datetime import datetime
import os
import threading

if os.environ.get("DISPLAY"):
    os.environ.setdefault("GDK_BACKEND", "x11")

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango

from agy_usage import Account, UsageUnavailable, discover_accounts, fetch_usage, load_usage, save_usage


CSS = b"""
window { background: transparent; font-family: Lato, sans-serif; }
.panel { background: #22232a; border: 1px solid #494c59; border-radius: 22px; }
label { color: #f4f4fa; }
.title { font-size: 22px; font-weight: 800; }
.account-title { font-size: 18px; font-weight: 800; }
.badge { color: #c6ceff; background: #343749; border-radius: 8px; padding: 5px 10px; font-size: 11px; font-weight: 700; }
.value { font-size: 66px; font-weight: 300; letter-spacing: -2px; }
.unit { color: #b9bdd0; font-size: 15px; padding-bottom: 15px; }
.remaining { color: #c6ceff; font-size: 15px; font-weight: 700; }
.detail { font-size: 15px; font-weight: 700; }
.caption { color: #b9bdd0; font-size: 12px; }
.status { color: #b9bdd0; font-size: 11px; }
.warning { color: #f5c879; }
.reset-box { background: #2e303a; border-radius: 12px; padding: 14px 16px; }
button { background: transparent; background-image: none; color: #f4f4fa; border: 1px solid #666b82; border-radius: 8px; padding: 7px 12px; box-shadow: none; text-shadow: none; font-size: 12px; }
button:hover { background: #363a4c; border-color: #c6ceff; }
button:focus, expander:focus { outline: 2px solid #c6ceff; outline-offset: 2px; }
button:disabled { color: #a4a8be; border-color: #555970; }
.close { border: none; padding: 5px 7px; }
separator { background: #454855; min-width: 1px; min-height: 1px; }
expander { color: #b9bdd0; }
"""


def label(text, style="caption", xalign=0):
    item = Gtk.Label(label=text, xalign=xalign)
    item.get_style_context().add_class(style)
    return item


def percent_text(percent):
    if percent <= 0:
        return "0%"
    if percent < 1:
        return "<1%"
    if 99 < percent < 100:
        return ">99%"
    if percent >= 100:
        return "100%"
    return f"{round(percent)}%"


def reset_text(when):
    return when.astimezone().strftime("%a, %b %-d at %-I:%M %p %Z")


def reset_countdown(when):
    minutes = max(0, int((when.timestamp() - datetime.now().timestamp()) // 60))
    if not minutes:
        return "Due now"
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"In {days}d {hours}h"
    if hours:
        return f"In {hours}h {minutes}m"
    return f"In {minutes}m"


class Meter(Gtk.DrawingArea):
    """Segmented usage meter, matching the Codex and Claude popups."""

    def __init__(self, name, used):
        super().__init__()
        self.used = used
        self.set_size_request(-1, 24)
        self.get_accessible().set_name(f"{name}: {percent_text(used)} used")
        self.connect("draw", self.draw_meter)

    def draw_meter(self, _widget, cr):
        count, gap, height = 32, 4, 12
        width = max(1, (self.get_allocated_width() - gap * (count - 1)) / count)
        y = (self.get_allocated_height() - height) / 2
        filled = self.used / 100 * count
        color = (0.72, 0.77, 1.0)
        if self.used >= 90:
            color = (1.0, 0.57, 0.57)
        elif self.used >= 75:
            color = (0.96, 0.78, 0.47)
        for i in range(count):
            x = i * (width + gap)
            cr.set_source_rgb(0.29, 0.31, 0.36)
            cr.rectangle(x, y, width, height)
            cr.fill()
            fraction = min(1, max(0, filled - i))
            if fraction:
                cr.set_source_rgb(*color)
                cr.rectangle(x, y, width * fraction, height)
                cr.fill()
        return False


def usage_row(name, row):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    heading = Gtk.Box(spacing=10)
    heading.pack_start(label(name, "detail"), True, True, 0)
    if row.fraction is not None:
        used = (1 - row.fraction) * 100
        heading.pack_end(label(f"{percent_text(used)} used", xalign=1), False, False, 0)
        box.add(heading)
        box.add(Meter(name, used))
    else:
        heading.pack_end(label(f"{row.amount:,g} remaining", xalign=1), False, False, 0)
        box.add(heading)
    if row.reset:
        box.add(label(f"Resets {reset_text(row.reset)}"))
    return box


class AccountSection:
    """State and widgets for one Antigravity account."""

    def __init__(self, account):
        self.account = account
        self.snapshot = load_usage(account.id)
        self.busy = False
        self.details = None
        self.badge = label("Usage", "badge")
        self.badge.set_valign(Gtk.Align.CENTER)
        self.limits = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.status = label("", "status")
        self.status.set_line_wrap(True)

    def show_loading(self):
        for child in self.limits.get_children():
            child.destroy()
        self.limits.add(label("Loading quota…"))
        self.limits.show_all()

    def set_status_updating(self):
        self.status.get_style_context().remove_class("warning")
        self.status.set_tooltip_text(None)
        self.status.set_text("Showing saved quota · updating…" if self.snapshot else "Checking quota…")

    def show_error(self, error):
        self.status.get_style_context().add_class("warning")
        self.status.set_tooltip_text(error)
        if self.snapshot:
            self.status.set_text("Saved quota · refresh failed")
            return
        for child in self.limits.get_children():
            child.destroy()
        message = label(error)
        message.set_line_wrap(True)
        message.set_max_width_chars(40)
        self.limits.add(message)
        self.limits.show_all()
        self.status.set_text("Could not update")

    def render(self):
        snapshot = self.snapshot
        if not snapshot:
            return
        expanded = True if self.details is None else self.details.get_expanded()
        self.details = None
        for child in self.limits.get_children():
            child.destroy()
        self.badge.set_text(snapshot.plan or "Usage")
        weekly = next((r for r in snapshot.rows if r.group == "Gemini" and r.period == "Weekly"), None)
        if weekly and weekly.fraction is not None:
            self.add_weekly(weekly)
        else:
            weekly = None

        other_rows = [r for r in snapshot.rows if r.group != "Gemini"]
        for row in snapshot.rows:
            if row.group == "Gemini" and row is not weekly:
                item = usage_row(f"Gemini {row.period.lower()} usage", row)
                if weekly:
                    item.set_margin_top(18)
                self.limits.add(item)
        if other_rows:
            groups = {r.group for r in other_rows}
            self.details = Gtk.Expander(label=next(iter(groups)) if len(groups) == 1 else "Other limits")
            self.details.set_margin_top(18)
            self.details.set_resize_toplevel(True)
            self.details.set_expanded(expanded or groups == {r.group for r in snapshot.rows})
            details_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            details_box.set_margin_top(12)
            self.details.add(details_box)
            for row in other_rows:
                details_box.add(usage_row(row.period if len(groups) == 1 else f"{row.group} · {row.period}", row))
            self.limits.add(self.details)

        self.limits.show_all()
        stamp = datetime.fromtimestamp(snapshot.checked_at).strftime("%-I:%M %p")
        self.status.set_text(f"{'Saved' if snapshot.is_stale else 'Updated'} at {stamp}")

    def add_weekly(self, row):
        used = (1 - row.fraction) * 100
        self.limits.add(label("Gemini weekly usage", "detail"))
        hero = Gtk.Box(spacing=12)
        value = label(percent_text(used), "value")
        hero.add(value)
        unit = label("used", "unit")
        unit.set_valign(Gtk.Align.END)
        hero.add(unit)
        self.limits.add(hero)
        self.limits.add(Meter("Gemini weekly usage", used))

        remaining = label(f"{percent_text(row.fraction * 100)} remaining this week", "remaining")
        remaining.set_margin_top(8)
        remaining.set_margin_bottom(22 if row.reset else 0)
        self.limits.add(remaining)
        if row.reset:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            box.get_style_context().add_class("reset-box")
            box.add(label("Weekly reset"))
            box.add(label(reset_countdown(row.reset), "detail"))
            box.add(label(reset_text(row.reset)))
            self.limits.add(box)


class UsageWindow(Gtk.ApplicationWindow):
    def __init__(self, app, accounts=None):
        super().__init__(application=app, title="Antigravity Usage")
        self.accounts = list(accounts) if accounts is not None else discover_accounts()
        if not self.accounts:
            self.accounts = [Account(id="default", name="Antigravity")]
        self.sections = [AccountSection(account) for account in self.accounts]
        single = len(self.sections) == 1

        self.set_default_size(424 if single else -1, -1)
        self.set_resizable(False)
        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.UTILITY)
        visual = self.get_screen().get_rgba_visual()
        if visual:
            self.set_visual(visual)
        self.set_app_paintable(True)
        self.alive = True
        self.cancel = threading.Event()
        self.connect("destroy", self.on_destroy)
        self.connect("key-press-event", self.on_key)

        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        panel.get_style_context().add_class("panel")
        self.add(panel)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.props.margin = 28
        panel.add(content)

        header = Gtk.Box(spacing=10)
        content.add(header)
        header.pack_start(label("Antigravity", "title"), False, False, 0)
        if single:
            header.pack_start(self.sections[0].badge, False, False, 0)
        else:
            count_badge = label(f"{len(self.sections)} accounts", "badge")
            count_badge.set_valign(Gtk.Align.CENTER)
            header.pack_start(count_badge, False, False, 0)
        close = Gtk.Button.new_from_icon_name("window-close-symbolic", Gtk.IconSize.MENU)
        close.get_style_context().add_class("close")
        close.set_tooltip_text("Close (Esc)")
        close.get_accessible().set_name("Close widget")
        close.connect("clicked", lambda *_: self.destroy())
        header.pack_end(close, False, False, 0)

        self.limits = self.sections[0].limits
        self.badge = self.sections[0].badge
        self.status = self.sections[0].status

        self.refresh = Gtk.Button(label="Refresh")
        self.refresh.set_tooltip_text("Refresh usage (R)")
        self.refresh.connect("clicked", lambda *_: self.start_fetch())

        if single:
            section = self.sections[0]
            section.limits.set_margin_top(24)
            content.add(section.limits)
            divider = Gtk.Separator()
            divider.set_margin_top(20)
            divider.set_margin_bottom(16)
            content.add(divider)

            footer = Gtk.Box(spacing=12)
            content.add(footer)
            section.status.set_max_width_chars(33)
            footer.pack_start(section.status, True, True, 0)
            footer.pack_end(self.refresh, False, False, 0)
            hint = label("Super + Shift + Y  ·  Mouse 12  ·  Esc to close", "status")
            hint.set_margin_top(16)
            content.add(hint)
        else:
            columns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20)
            columns.set_margin_top(20)
            content.add(columns)
            for idx, section in enumerate(self.sections):
                if idx > 0:
                    columns.pack_start(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL), False, False, 0)
                column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
                column.set_size_request(368, -1)
                account_header = Gtk.Box(spacing=10)
                account_name = label(section.account.name, "account-title")
                account_name.set_max_width_chars(22)
                account_name.set_ellipsize(Pango.EllipsizeMode.END)
                account_header.pack_start(account_name, False, False, 0)
                account_header.pack_start(section.badge, False, False, 0)
                column.pack_start(account_header, False, False, 0)
                section.limits.set_margin_top(16)
                column.pack_start(section.limits, False, False, 0)
                section.status.set_max_width_chars(44)
                section.status.set_margin_top(16)
                column.pack_end(section.status, False, False, 0)
                columns.pack_start(column, False, False, 0)

            divider = Gtk.Separator()
            divider.set_margin_top(20)
            divider.set_margin_bottom(16)
            content.add(divider)

            footer = Gtk.Box(spacing=12)
            content.add(footer)
            hint = label("Super + Shift + Y  ·  Mouse 12  ·  Esc to close", "status")
            hint.set_valign(Gtk.Align.CENTER)
            footer.pack_start(hint, True, True, 0)
            footer.pack_end(self.refresh, False, False, 0)

        for section in self.sections:
            if section.snapshot:
                section.render()
            else:
                section.show_loading()
        self.show_all()
        if any(not s.snapshot or s.snapshot.is_stale for s in self.sections):
            self.start_fetch(only_stale=True)

    @property
    def details(self):
        return self.sections[0].details

    @property
    def snapshot(self):
        return self.sections[0].snapshot

    @property
    def busy(self):
        return any(section.busy for section in self.sections)

    def on_destroy(self, *_):
        self.alive = False
        self.cancel.set()

    def on_key(self, _widget, event):
        if event.keyval == Gdk.KEY_Escape:
            self.destroy()
            return True
        if event.keyval in (Gdk.KEY_r, Gdk.KEY_R):
            self.start_fetch()
            return True
        return False

    def start_fetch(self, only_stale=False):
        targets = [
            section for section in self.sections
            if not section.busy and (not only_stale or not section.snapshot or section.snapshot.is_stale)
        ]
        if not targets:
            return
        for section in targets:
            section.busy = True
            section.set_status_updating()
            threading.Thread(target=self._fetch_section, args=(section,), daemon=True).start()
        self.refresh.set_sensitive(False)

    def _fetch_section(self, section):
        try:
            snapshot = save_usage(
                fetch_usage(self.cancel, account=section.account),
                account_id=section.account.id,
            )
        except (UsageUnavailable, OSError) as error:
            GLib.idle_add(self.finish_fetch, section, None, str(error))
        else:
            GLib.idle_add(self.finish_fetch, section, snapshot, None)

    def finish_fetch(self, section, snapshot, error):
        if not self.alive:
            return False
        section.busy = False
        self.refresh.set_sensitive(not any(item.busy for item in self.sections))
        if error:
            section.show_error(error)
        else:
            section.snapshot = snapshot
            section.render()
        return False

    def render(self):
        for section in self.sections:
            if section.snapshot:
                section.render()


class UsageApplication(Gtk.Application):
    def do_activate(self):
        existing = self.get_active_window()
        if existing:
            existing.destroy()
            return
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        UsageWindow(self).present()


if __name__ == "__main__":
    raise SystemExit(UsageApplication(application_id="dev.musel.AntigravityUsage").run([]))

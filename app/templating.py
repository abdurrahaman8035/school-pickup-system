"""Shared Jinja2 template configuration with Africa/Lagos timezone filters."""

from fastapi.templating import Jinja2Templates

from app.timezone import LAGOS_TZ_NAME, format_lagos, now_lagos, to_lagos, today_lagos

templates = Jinja2Templates(directory="app/templates")

# Register Africa/Lagos timezone filters and globals for consistent template rendering
templates.env.filters["lagos_time"] = format_lagos
templates.env.filters["to_lagos"] = to_lagos

templates.env.globals["APP_TIMEZONE"] = LAGOS_TZ_NAME
templates.env.globals["APP_TIMEZONE_LABEL"] = "Africa/Lagos (WAT, UTC+1)"
templates.env.globals["now_lagos"] = now_lagos
templates.env.globals["today_lagos"] = today_lagos

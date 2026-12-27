from pathlib import Path
import re
import sys

app_path = Path("app.py")
war_js_path = Path("war_system.js")

if not app_path.is_file():
    raise SystemExit("خطا: app.py در پوشه فعلی پیدا نشد.")
if not war_js_path.is_file():
    raise SystemExit("خطا: war_system.js در پوشه فعلی پیدا نشد.")

src = app_path.read_text(encoding="utf-8")

# 1) Register the war API router once, immediately after FastAPI app creation.
router_line = "from war_system import router as war_router\napp.include_router(war_router)"
if "app.include_router(war_router)" not in src:
    anchor = 'app = FastAPI(title="Dad Naghshe API")'
    if anchor not in src:
        raise SystemExit("خطا: محل app = FastAPI(...) پیدا نشد؛ app.py را تغییر نده.")
    src = src.replace(anchor, anchor + "\n\n" + router_line, 1)

# 2) Inject the war UI into the HTML served by home().
if 'war_system.js' not in src:
    anchor = 'html = path.read_text(encoding="utf-8")'
    if anchor not in src:
        raise SystemExit("خطا: محل خواندن index.html پیدا نشد؛ app.py را تغییر نده.")
    injection = (
        anchor
        + '\n    war_js_path = BASE / "war_system.js"'
        + '\n    if war_js_path.is_file():'
        + '\n        war_js = war_js_path.read_text(encoding="utf-8")'
        + '\n        war_injection = "<script>" + war_js + "</script>"'
        + '\n        html = html.replace("</body>", war_injection + "</body>", 1) if "</body>" in html else html + war_injection'
    )
    src = src.replace(anchor, injection, 1)

# Keep the original file safe: write a backup before replacing it.
backup = Path("app.py.before_war_backup")
if not backup.exists():
    backup.write_text(app_path.read_text(encoding="utf-8"), encoding="utf-8")
app_path.write_text(src, encoding="utf-8")
print("اتصال اولیه انجام شد.")
print("نسخه پشتیبان: app.py.before_war_backup")
print("توجه: این کار فقط API و پنل آزمایشی جنگ را وصل می‌کند؛ ارتش/استان‌های واقعی هنوز یکپارچه نشده‌اند.")

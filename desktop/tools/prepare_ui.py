"""Turns the Vite build into the offline Desktop UI: local font, own start link, no external address. Fails on anything unexpected."""
import re
import shutil
import sys
from pathlib import Path

ui, fonts = Path(sys.argv[1]), Path(sys.argv[2])
index = ui / "index.html"
text = index.read_text(encoding="utf-8")
text, n = re.subn(r'<link[^>]+(fonts\.googleapis\.com|fonts\.gstatic\.com)[^>]*>', "", text)
if n != 3:
    sys.exit(f"Expected 3 web-font links, found {n}.")
(ui / "fonts").mkdir(exist_ok=True)
for name in ("caveat-latin.woff2", "OFL.txt"):
    shutil.copy2(fonts / name, ui / "fonts" / name)
(ui / "fonts" / "caveat.css").write_text(
    "@font-face{font-family:'Caveat';font-style:normal;font-weight:600 700;font-display:swap;src:url('caveat-latin.woff2') format('woff2')}\n", encoding="utf-8")
text = text.replace("</head>", '<link rel="stylesheet" href="./fonts/caveat.css"></head>', 1).replace("<title>GST → Tally Import</title>", "<title>GSTR2Tally Desktop</title>")
index.write_text(text, encoding="utf-8")

links = 0
for js in (ui / "assets").glob("*.js"):
    body = js.read_text(encoding="utf-8")
    links += body.count("gstr2tally-connector:start")
    js.write_text(body.replace("gstr2tally-connector:start", "gstr2tally-desktop-connector:start"), encoding="utf-8", newline="")
if links != 1:
    sys.exit(f"Expected 1 Connector start link, found {links}.")

allowed = {"www.w3.org", "react.dev", "reactjs.org", "127.0.0.1"}   # XML namespaces, React error pages (text), this PC
for path in ui.rglob("*"):
    if path.suffix in (".js", ".css", ".html"):
        for host in re.findall(r"https?://([A-Za-z0-9.-]+)", path.read_text(encoding="utf-8")):
            if host not in allowed:
                sys.exit(f"External address {host} in {path.name}.")
print("Desktop UI ready.")

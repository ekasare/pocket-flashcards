"""Rebuild Pocket Flashcards from the local Anki collection and publish it to GitHub Pages.

Run:  python tools/update.py            (rebuild + publish)
      python tools/update.py --no-push  (rebuild only)
"""
import html, json, os, re, shutil, sqlite3, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
ANKI_PROFILE = os.path.join(os.environ["APPDATA"], "Anki2", "User 1")


def clean(text):
    """Anki field HTML -> plain text with line breaks."""
    text = re.sub(r"(?i)<br\s*/?>|</div>|</p>|</li>", "\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "• ", text)
    text = re.sub(r"(?s)<[^>]+>", "", text)
    text = html.unescape(text).replace("\xa0", " ")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


CLOZE = re.compile(r"\{\{c(\d+)::(.*?)(?:::(.*?))?\}\}", re.S)


def cloze_pair(text, num):
    def q(m):
        if m.group(1) != str(num):
            return m.group(2)
        return "[" + (m.group(3) or "...") + "]"
    return CLOZE.sub(q, text), CLOZE.sub(lambda m: m.group(2), text)


def export_cards():
    tmp = tempfile.mkdtemp(prefix="pocket-flashcards-")
    try:
        for name in os.listdir(ANKI_PROFILE):
            if name.startswith("collection.anki2"):
                shutil.copy2(os.path.join(ANKI_PROFILE, name), tmp)
        db = sqlite3.connect(os.path.join(tmp, "collection.anki2"))
        decks = dict(db.execute("select id, name from decks"))
        types = dict(db.execute("select id, name from notetypes"))
        cards, skipped = [], 0
        rows = db.execute(
            "select c.id, n.id, n.flds, n.tags, c.did, n.mid, c.ord "
            "from cards c join notes n on n.id = c.nid order by c.did, n.id, c.ord")
        for cid, nid, flds, tags, did, mid, ord_ in rows:
            fields = flds.split("\x1f")
            kind = types.get(mid, "")
            if "Cloze" in kind:
                q, a = cloze_pair(fields[0], ord_ + 1)
                extra = clean(fields[1]) if len(fields) > 1 else ""
                q, a = clean(q), clean(a) + ("\n\n" + extra if extra else "")
            elif len(fields) >= 2:
                q, a = clean(fields[0]), clean(fields[1])
                if ord_ == 1:  # reversed card
                    q, a = a, q
            else:
                q, a = "", ""
            if not q or not a:  # image-only or empty cards
                skipped += 1
                continue
            # keep the original note id for forward cards so saved progress still matches
            card_id = nid if ord_ == 0 else cid
            deck = decks.get(did, "Default").replace("\x1f", " / ")
            cards.append({"id": card_id, "d": deck, "q": q, "a": a, "t": tags.split()})
        db.close()
        return cards, skipped
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


HEAD = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Pocket Flashcards</title>
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<meta name="apple-mobile-web-app-title" content="Flashcards">
<meta name="theme-color" content="#eef1f4" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#10151c" media="(prefers-color-scheme: dark)">
<link rel="manifest" href="manifest.webmanifest">
<link rel="apple-touch-icon" href="icon-180.png">
<link rel="icon" href="icon-192.png">
<style>*,*::before,*::after{box-sizing:border-box}body{margin:0}[hidden]{display:none!important}button{-webkit-user-select:none;user-select:none}</style>
</head>
<body>
"""
TAIL = """
<script>
if("serviceWorker" in navigator){addEventListener("load",()=>navigator.serviceWorker.register("sw.js").catch(()=>{}))}
</script>
</body>
</html>
"""


def build(cards):
    body = open(os.path.join(TOOLS, "template.html"), encoding="utf-8").read()
    for drop in ('<title>Pocket Flashcards</title>\n',
                 '<meta name="claude:viewport-fit-sides" content="cover">\n',
                 '<meta name="apple-mobile-web-app-capable" content="yes">\n'):
        body = body.replace(drop, "")
    body = body.replace("padding-block:14px 16px",
                        "padding-top:calc(14px + env(safe-area-inset-top,0px));"
                        "padding-bottom:calc(16px + env(safe-area-inset-bottom,0px))")
    body = body.replace("<span>Progress is saved on this device</span>",
                        "<span>Works offline · progress saved on this device</span>")
    data = json.dumps(cards, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    body = body.replace("__CARDS__", data)
    with open(os.path.join(ROOT, "index.html"), "w", encoding="utf-8", newline="\n") as f:
        f.write(HEAD + body + TAIL)


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def main():
    if not os.path.isdir(ANKI_PROFILE):
        sys.exit(f"Could not find your Anki profile at {ANKI_PROFILE}")
    cards, skipped = export_cards()
    if not cards:
        sys.exit("No cards found in Anki, so nothing was changed.")
    build(cards)
    per_deck = {}
    for c in cards:
        per_deck[c["d"]] = per_deck.get(c["d"], 0) + 1
    print(f"Built the app with {len(cards)} cards:")
    for d, n in per_deck.items():
        print(f"  {d}: {n}")
    if skipped:
        print(f"Skipped {skipped} card(s) with no text (for example image-only cards).")

    if "--no-push" in sys.argv:
        return
    git("add", "-A")
    if git("diff", "--cached", "--quiet").returncode == 0:
        print("\nNo changes since the last update. The app is already up to date.")
        return
    git("commit", "-q", "-m", f"Update cards ({len(cards)} cards)")
    push = git("push", "-q")
    if push.returncode != 0:
        sys.exit("Could not publish to GitHub:\n" + push.stderr)
    print("\nPublished. In about a minute, open the app online to get the new cards:")
    print("https://ekasare.github.io/pocket-flashcards/")


if __name__ == "__main__":
    main()

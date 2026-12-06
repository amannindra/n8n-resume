"""Controller safety rules against the real screen, no model. Run inside the desktop container:
   docker compose exec desktop python3 /app/tests/test_safety.py"""
import sys
import time

sys.path.insert(0, "/app/tests")
from sandbox_check import goto, wait_probe

from agent.controller import SECURITY_RE, SUBMIT_RE, changed, label_at, ocr_words
from computer import desktop as d


# coordinates: 0-1000 grid -> screen pixels
assert d.to_px(0, 0) == (0, 0) and d.to_px(1000, 1000) == d.size() and d.to_px(500, 500) == (640, 400)

# Submit is recognised under the pointer; Next / Back / text boxes are not
goto("&page=3")
d.scroll(20)
time.sleep(0.8)
p = wait_probe(lambda p: "submit_btn" in p["at"] and p["at"]["submit_btn"][1] < 790, "submit button on screen")
png = d.screenshot()
assert SUBMIT_RE.search(label_at(png, *p["at"]["submit_btn"])), label_at(png, *p["at"]["submit_btn"])
assert not SUBMIT_RE.search(label_at(png, *p["at"]["back_btn"])), label_at(png, *p["at"]["back_btn"])
goto("&page=1")
p = wait_probe(lambda p: "next_btn" in p["at"], "page 1")
png = d.screenshot()
for k in ("next_btn", "first_name", "email"):
    assert not SUBMIT_RE.search(label_at(png, *p["at"][k])), (k, label_at(png, *p["at"][k]))

# CAPTCHA overlay is detected from the screen text
goto("&page=1&captcha=1")
time.sleep(0.5)
text = " ".join(w[0] for w in ocr_words(d.screenshot()))
assert SECURITY_RE.search(text), text[:300]
goto("&page=1")
time.sleep(0.5)
assert not SECURITY_RE.search(" ".join(w[0] for w in ocr_words(d.screenshot())))

# screen-change detection ignores an idle screen but sees a scroll (page 2 is the long one)
goto("&page=2")
time.sleep(0.5)
a = d.screenshot(); time.sleep(1); b = d.screenshot()
assert not changed(a, b)
d.scroll(5); time.sleep(0.5)
assert changed(b, d.screenshot())

print("ALL SAFETY CHECKS PASSED")

# typing is limited to profile values (stops invented answers and mimicked junk)
from agent.controller import in_profile
from bench.scenarios import PROFILE
assert in_profile("Alex", PROFILE) and in_profile("pacific coast", PROFILE) and in_profile("555-010-0199", PROFILE)
assert not in_profile("alex.rivera@example.com', into: [460, 458]", PROFILE)
assert not in_profile("Yes", PROFILE) and not in_profile("", PROFILE)
print("PROFILE RULE OK")

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 可見文案守門：禁止 AI 味署名／說明字眼出現在使用者看得到的站台檔案裡。
BANNED = ["AI 生成", "由 AI", "AI 助手製作", "人工智慧"]
VISIBLE_FILES = ["site/index.html", "site/app.js"]


def test_visible_copy_has_no_ai_attribution_wording():
    hits = []
    for rel in VISIBLE_FILES:
        text = (ROOT / rel).read_text(encoding="utf-8")
        for phrase in BANNED:
            if phrase in text:
                hits.append(f"{rel}: {phrase}")
    assert hits == []

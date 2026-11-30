"""Generate fictional DOCX and PDF materials in the isolated test directory."""
from __future__ import annotations

import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pymupdf

from test_paths import MATERIALS as OUT

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

CITATIONS = [
    # (kind, id, sentence-with-quote, note text)
    ("footnote", 1, "档案记载显示，“A subscription of 500 pounds was recorded.”",
     "John Smith. A History of Subscriptions. London: Example Press, 2006: 12."),
    ("footnote", 2, "审计记录表明，“The ledger was audited annually.”",
     "John Smith. A History of Subscriptions. London: Example Press, 2006: 12-13."),
    ("footnote", 3, "学会决议写道，“The society resolved to publish its transactions for the benefit of members.”",
     "John Smith. A History of Subscriptions. London: Example Press, 2006: 13-14."),
    ("footnote", 4, "有研究指出，“This passage does not exist in the source.”",
     "John Smith. A History of Subscriptions. London: Example Press, 2006: 15."),
    ("footnote", 5, "改革之后，“Membership rose sharply after the reform.”",
     "John Smith. A History of Subscriptions. London: Example Press, 2006: 20."),
    ("endnote", 1, "中文研究认为，“订阅制度的核心在于定期缴付。”",
     "王小明：《订阅制度研究》，北京：样例出版社，2010年，第22页。"),
]


def esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build_docx(path: Path, citations, title="订阅制度史研究（合成测试稿）"):
    body = [f'<w:p><w:r><w:t xml:space="preserve">{esc(title)}</w:t></w:r></w:p>',
            '<w:p><w:r><w:t xml:space="preserve">本文所有人物、机构与数据均为虚构，仅用于复刻验收。</w:t></w:r></w:p>']
    for kind, num, sentence, _ in citations:
        tag = "footnoteReference" if kind == "footnote" else "endnoteReference"
        body.append(f'<w:p><w:r><w:t xml:space="preserve">{esc(sentence)}</w:t></w:r>'
                    f'<w:r><w:{tag} w:id="{num}"/></w:r></w:p>')
    document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<w:document xmlns:w="{W}" xmlns:r="{R}"><w:body>'
                + "".join(body) + '<w:sectPr/></w:body></w:document>')

    def notes_xml(kind):
        tag = "footnote" if kind == "footnote" else "endnote"
        items = [f'<w:{tag} w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:{tag}>',
                 f'<w:{tag} w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:{tag}>']
        for k, num, _, note in citations:
            if k != kind:
                continue
            ref = "footnoteRef" if kind == "footnote" else "endnoteRef"
            items.append(f'<w:{tag} w:id="{num}"><w:p><w:r><w:{ref}/></w:r>'
                         f'<w:r><w:t xml:space="preserve"> {esc(note)}</w:t></w:r></w:p></w:{tag}>')
        return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<w:{tag}s xmlns:w="{W}">' + "".join(items) + f'</w:{tag}s>')

    content_types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>'
        '<Override PartName="/word/endnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.endnotes+xml"/>'
        '</Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="{R}/officeDocument" Target="word/document.xml"/>'
        '</Relationships>')
    doc_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="{R}/footnotes" Target="footnotes.xml"/>'
        f'<Relationship Id="rId2" Type="{R}/endnotes" Target="endnotes.xml"/>'
        '</Relationships>')
    with ZipFile(path, "w", ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", document)
        z.writestr("word/_rels/document.xml.rels", doc_rels)
        z.writestr("word/footnotes.xml", notes_xml("footnote"))
        z.writestr("word/endnotes.xml", notes_xml("endnote"))


def simple_pdf(path, pages_spec, font="helv"):
    """pages_spec: list of (paragraphs, printed_number_or_None).

    A number may be (value, "top") to place it as a header instead of a footer.
    """
    doc = pymupdf.open()
    for paragraphs, number in pages_spec:
        page = doc.new_page(width=595, height=842)
        y = 72
        position = "bottom"
        if isinstance(number, tuple):
            number, position = number
        if number is not None and position == "top":
            page.insert_text((290, 50), str(number), fontname="helv", fontsize=10)
        for para in paragraphs:
            rect = pymupdf.Rect(56, y, 539, 760)
            leftover = page.insert_textbox(rect, para, fontname=font, fontsize=11, lineheight=1.4)
            used = 760 - y - leftover if leftover >= 0 else 760 - y
            y += max(used, 20) + 10
        if number is not None and position == "bottom":
            page.insert_text((290, 800), str(number), fontname="helv", fontsize=10)
    doc.save(path)
    doc.close()


def make_source_a():
    spec = [
        (["A History of Subscriptions", "John Smith", "Example Press, London", "2006",
          "All persons and data in this volume are fictional."], None),
        (["Chapter One: The Early Records",
          "The society kept its accounts in a large folio volume. A subscription of 500 pounds was recorded. "
          "The entry names no donor, and the clerk added a marginal note in a later hand.",
          "The ledger was audited annually. Members were expected to pay before the spring meeting, "
          "and arrears were carried forward without interest."], 12),
        (["Chapter Two: Growth and Reform",
          "The ledger was audited annually. By the third decade the society employed a paid secretary.",
          "Membership rose sharply after the reform. New members joined from the provinces, "
          "and the annual list grew to several hundred names.",
          "The society resolved to publish its transactions"], (13, "top")),
        (["for the benefit of members. The first volume appeared in the following year "
          "and was distributed to every subscriber in good standing.",
          "Later volumes included reports of the committee and notices of meetings."], 14),
        (["Chapter Three: Decline",
          "Wars and taxation reduced the surplus. The committee sold part of the library "
          "and reduced the size of the annual volume.",
          "The final meeting was held in a rented room above a bookseller's shop."], 15),
    ]
    simple_pdf(OUT / "source-a.pdf", spec)


def make_source_b():
    spec = [
        (["订阅制度研究", "王小明 著", "样例出版社·北京", "2010年",
          "本书人物与数据均为虚构。"], None),
        (["第一章 订阅的起源",
          "订阅制度的核心在于定期缴付。早期的学会依靠会员的年度缴付维持出版与聚会，"
          "缴付记录往往保存在账册之中，并由专人逐年审核。",
          "本章讨论订阅制度在十八世纪的演变，以及它与出版业之间的密切关系。"], 22),
        (["第二章 制度的扩散",
          "随着印刷成本的下降，订阅出版逐渐扩展到地方城市。会员名单的刊印既是荣誉，"
          "也是催缴的工具。账册、名单与会议记录共同构成了制度史研究的基本材料。"], 23),
    ]
    simple_pdf(OUT / "source-b.pdf", spec, font="china-s")


def make_scan():
    src = pymupdf.open(OUT / "source-a.pdf")
    doc = pymupdf.open()
    for index in (1, 2):
        pix = src[index].get_pixmap(dpi=150)
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, pixmap=pix)
    doc.save(OUT / "scan.pdf")
    doc.close()
    src.close()


def make_notes_long():
    para = ("The history of subscription publishing shows how learned societies financed "
            "their work before the modern grant system existed. Members paid an annual sum "
            "and received the printed transactions in return. The arrangement bound the "
            "printer, the editor and the reader into a single commercial circuit. ")
    spec = []
    for i in range(8):
        body = [f"Section {i + 1}: Notes on the Subscription Economy",
                para * 3, (para + "Accounts were kept with care, and auditors reviewed them each spring. ") * 2]
        spec.append((body, i + 1))
    simple_pdf(OUT / "notes-long.pdf", spec)


def make_bad_files():
    (OUT / "corrupt.pdf").write_bytes(b"%PDF-1.4\nthis is not a real pdf body\n")
    (OUT / "wrongtype.txt").write_text("plain text, not a PDF", encoding="utf-8")
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Encrypted synthetic file.")
    doc.save(OUT / "encrypted.pdf", encryption=pymupdf.PDF_ENCRYPT_AES_256,
             owner_pw="owner-secret", user_pw="user-secret")
    doc.close()
    with (OUT / "oversize.pdf").open("wb") as f:
        f.write(b"%PDF-1.4\n")
        f.write(b"0" * (101 * 1024 * 1024))
    (OUT / "duplicate-a.pdf").write_bytes((OUT / "source-a.pdf").read_bytes())


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    build_docx(OUT / "thesis-main.docx", CITATIONS)
    build_docx(OUT / "thesis-plain.docx", [], title="无脚注合成稿")
    build_docx(OUT / "thesis-variant.docx", CITATIONS, title="订阅制度史研究（合成变体稿）")
    make_source_a()
    make_source_b()
    make_scan()
    make_notes_long()
    make_bad_files()
    # Self-check with the baseline parser
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from parse_footnotes import parse_docx
    parsed = parse_docx(OUT / "thesis-main.docx")
    summary = [{"id": c["id"], "kind": c["kind"], "excerpt": c["excerpt"],
                "cited_page": c["cited_page"], "sentence": c["sentence"]} for c in parsed["citations"]]
    (OUT / "parse-check.json").write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    for name in ("source-a.pdf", "source-b.pdf", "scan.pdf", "notes-long.pdf"):
        d = pymupdf.open(OUT / name)
        print(name, "pages:", len(d), "text-p2:", repr(d[1].get_text("text", sort=True)[:80]))
        d.close()


if __name__ == "__main__":
    main()
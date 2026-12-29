from __future__ import annotations

import base64
import json
import random
import re
from types import SimpleNamespace

import httpx
import openai
import pytest

from track2_harness.agent import VNPTAgent
from track2_harness.fact_compactor import MIN_TURNS_BETWEEN_SUMMARIES, FactCompactor, estimate_messages_tokens
from track2_harness.pinned_facts import MAX_FACTS_CHARS, PinnedFacts, codes_in, long_names, short_names
from track2_harness.protocols import BootstrapInfo, ImagePayload, ToolResult
from track2_harness.tools.shell import SHORTENED_MARK, command_path, show_page

TASK = (
    "=== NHIỆM VỤ ===\nXử lý các yêu cầu HS-201, HS-202 trong /app/files, ghi /app/output/ket_qua.json.\n\n"
    "=== ẢNH CHỤP MÔI TRƯỜNG (TURN 0) ===\ncwd=/app\n"
)
HIDDEN = "[omitted earlier tool output"
IMAGE_HIDDEN = "[earlier screenshot omitted"


def start():
    return [{"role": "system", "content": "Quy tắc"}, {"role": "user", "content": TASK}]


def png(width=640, height=900):
    header = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + width.to_bytes(4, "big") + height.to_bytes(4, "big")
    return "data:image/png;base64," + base64.b64encode(header + bytes(40)).decode()


def reply(call_id, name="run_shell", text="", **arguments):
    function = {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}
    return {"role": "assistant", "content": text, "tool_calls": [{"id": call_id, "type": "function", "function": function}]}


def result(call_id, body, code=0, saved=""):
    note = f" | full output: {saved}" if saved else ""
    return {"role": "tool", "tool_call_id": call_id, "content": f"[exit_code={code}{note}]\n{body}"}


def shell_turn(call_id, command, body, code=0, saved="", text=""):
    return [reply(call_id, command=command, text=text), result(call_id, body, code, saved)]


def view_turn(call_id, *pages, text="", **options):
    calls = [reply(f"{call_id}{n}", "inspect_image", path=f"/app/files/{file}", page=page, **options)["tool_calls"][0] for n, (file, page) in enumerate(pages)]
    results = [{"role": "tool", "tool_call_id": call["id"], "content": f"Loaded image {file}#page={page}"} for call, (file, page) in zip(calls, pages)]
    parts = [{"type": "text", "text": "[Image from inspect_image]"}, {"type": "image_url", "image_url": {"url": png()}}] * len(pages)
    return [{"role": "assistant", "content": text, "tool_calls": calls}, *results, {"role": "user", "content": parts}]


def big_turn(number, size=6_000):
    command = f"cat /app/files/so_{number}.txt"
    return shell_turn(f"b{number}", command, f"dòng {number} " * (size // 8), text=f"suy luận {number} " * 200)


def small_compactor(**options):
    return FactCompactor(summarize_threshold_tokens=6_000, min_threshold_tokens=6_000, **options)


def batch(count, size=5_000, images=False):
    calls = [reply(f"m{n}", path=f"/app/files/anh_{n}.png")["tool_calls"][0] for n in range(count)]
    messages = [{"role": "assistant", "content": "", "tool_calls": calls}]
    messages += [result(f"m{n}", f"kết quả {n} " + "x" * size) for n in range(count)]
    if images:
        parts = []
        for n in range(count):
            parts.append({"type": "text", "text": f"[Image from inspect_image: /app/files/anh_{n}.png]"})
            parts.append({"type": "image_url", "image_url": {"url": png()}})
        messages.append({"role": "user", "content": parts})
    return messages


def commands_in(messages):
    calls = [call for message in messages if message["role"] == "assistant" for call in message["tool_calls"]]
    return [json.loads(call["function"]["arguments"])["command"] for call in calls]


def text_in(messages):
    return json.dumps(messages, ensure_ascii=False)


def images_in(messages):
    parts = [part for message in messages if isinstance(message["content"], list) for part in message["content"]]
    return sum(part["type"] == "image_url" for part in parts)


async def play(compactor, turns, summarizer=None):
    messages = start()
    for turn in turns:
        messages = await compactor.compact_with_llm(messages, summarizer=summarizer)
        messages += turn
    return await compactor.compact_with_llm(messages, summarizer=summarizer)


def facts_of(*turns):
    facts = PinnedFacts(TASK)
    for turn in turns:
        for message in turn:
            facts.observe(message)
    return facts.render()


def notes_of(*turns):
    row = next((line for line in facts_of(*turns).splitlines() if line.startswith("- Ghi chú")), ": ")
    return dict(note.split(": ", 1) for note in row.partition(": ")[2].split(" ¶ ") if note)


async def test_the_newest_turn_is_never_hidden():
    out = await play(FactCompactor(), [big_turn(0), batch(10, images=True)])
    newest = out[-12:]
    assert all(HIDDEN not in str(message["content"]) for message in newest)
    assert images_in(newest) == 10


async def test_a_huge_new_turn_still_fits_the_context_window():
    turn = batch(11, 12_000)
    turn[4]["content"] = "ngắn"
    results = [message["content"] for message in (await play(FactCompactor(), [turn]))[-11:]]
    assert 30_000 < sum(map(len, results)) <= 40_000
    assert results[3] == "ngắn"
    assert all(text.startswith("[exit_code=0]\nkết quả") and "truncated" in text for text in results[4:])
    usual = batch(3, 12_000)
    assert (await play(FactCompactor(), [usual]))[-3:] == usual[-3:]


async def test_too_many_new_images_are_announced_instead_of_dropped():
    turn = batch(12)
    turn.append({"role": "user", "content": [{"type": "image_url", "image_url": {"url": png(1_600, 1_600)}} for _ in range(12)]})
    out = await play(FactCompactor(), [turn])
    assert 0 < images_in(out) < 12
    assert text_in(out).count("CHƯA HIỂN THỊ") == 12 - images_in(out)


async def test_images_come_with_one_reminder_and_leave_without_it():
    compactor = FactCompactor(keep_recent_images=2)
    first = await play(compactor, [batch(4, 50, images=True)])
    assert text_in(first).count("tên_file#trang") == 1
    out = await compactor.compact_with_llm(first + batch(3, 50, images=True))
    assert text_in(out).count("tên_file#trang") == 1
    assert text_in(out).count(IMAGE_HIDDEN) == 1
    assert images_in(out) == 3


async def test_opening_a_page_again_brings_back_the_old_note():
    task = TASK + "PDF chỉ là ảnh scan (xem bằng inspect_image): /app/files/don_{1..3}.pdf (2 trang/file)\n"
    messages = [{"role": "system", "content": "Quy tắc"}, {"role": "user", "content": task}]
    compactor, hints = FactCompactor(), []
    turns = [
        view_turn("a", ("don_1.pdf", 1), ("don_2.pdf", 1)),
        view_turn("b", ("don_1.pdf", 1), text="don_1.pdf#1: HS-201, đã duyệt ✓"),
        view_turn("c", ("don_1.pdf", 1), crop_box=[0, 0, 500, 500]),
        shell_turn("d", "ls", "don_1.pdf"),
    ]
    for turn in turns:
        messages = await compactor.compact_with_llm(messages + turn)
        hints.append([part["text"] for part in messages[-1]["content"] if "Bạn đang mở lại" in part.get("text", "")] if turn[-1]["role"] == "user" else [])
    assert [len(hint) for hint in hints] == [0, 1, 0, 0]
    assert "don_1.pdf#1 (lần 2, đã ghi: HS-201, đã duyệt ✓)" in hints[1][0]
    assert "Ảnh, trang scan chưa xem: /app/files/: don_{1,2}.pdf p2, don_3.pdf p1-2." in hints[1][0]
    assert "Bạn đang mở lại" not in text_in(messages)


async def test_fewer_images_are_sent_after_the_model_refuses_many():
    compactor = FactCompactor()
    messages = await play(compactor, [batch(8, 50, images=True)])
    assert images_in(messages) == 8
    assert compactor.reduce_images() is True
    messages = await compactor.compact_with_llm(messages)
    assert images_in(messages) == 3 and text_in(messages).count("CHƯA HIỂN THỊ") == 5
    assert compactor.reduce_images() is False
    assert [event["event"] for _, event in compactor.take_events()] == ["image_limit"]


async def test_old_scripts_are_shortened_once_a_newer_version_exists():
    lines = [f"print('bước số {n} của chương trình')" for n in range(60)]
    versions = ["\n".join(lines[:50] + [f"print({v})"]) for v in range(5)]
    turns = [shell_turn(f"s{v}", script, "ok") for v, script in enumerate(versions)]
    out = await play(FactCompactor(), turns)
    commands = commands_in(out)
    assert commands[-1] == versions[-1] and len(commands) == 5
    for script, command in zip(versions, commands[:-1]):
        head, cut, tail = re.split(r"\n(\[…[^\n]*)\n", command)
        assert script.startswith(head) and script.endswith(tail) and len(command) < 700 and "\n" in head and "\n" in tail
        hidden = len(script) - len(head) - len(tail)
        assert cut == f"{SHORTENED_MARK} {hidden} ký tự, đã có bản mới hơn ở dưới, bản đủ: {command_path(script)} …]"
    assert [message["content"] for message in out if message["role"] == "tool"] == ["[exit_code=0]\nok"] * 5

    unique = "\n".join(f"dong_{n} = tinh_toan_rieng({n})" for n in range(60))
    out = await play(FactCompactor(), [shell_turn("u", unique, "ok"), *turns[:4]])
    assert commands_in(out)[0] == unique


async def test_old_scripts_point_to_their_file_before_a_summary_is_needed():
    scripts = [f"cat > /tmp/buoc_{n}.py <<'EOF'\n" + "\n".join(f"x_{n}_{i} = {i}" for i in range(700)) + "\nEOF" for n in range(6)]
    turns = [shell_turn(f"s{n}", script, "ok") for n, script in enumerate(scripts)]
    turns[1][1]["content"] = "Lệnh chưa chạy: nội dung có ký tự xuống dòng"
    asked = []

    async def summarizer(text):
        asked.append(text)
        return "tóm tắt"

    out = await play(FactCompactor(), turns, summarizer)
    assert not asked
    commands = commands_in(out)
    assert commands[3:] == scripts[3:] and all(command.startswith(f"cat > /tmp/buoc_{n}.py") for n, command in enumerate(commands))
    states = [f"bản đủ: {command_path(scripts[0])} …]", "lệnh này KHÔNG chạy …]", f"bản đủ: {command_path(scripts[2])} …]"]
    assert all(state in command and len(command) < 700 for state, command in zip(states, commands))


async def test_hiding_an_old_result_keeps_what_the_script_did():
    script = "\n".join(f"dong_{n} = tinh_toan_rieng({n})" for n in range(1_000))
    turns = [shell_turn("s", script, "kết quả rất dài " * 400), *(shell_turn(f"n{n}", f"ls {n}", "x" * 4_000) for n in range(6))]
    out = await play(FactCompactor(), turns)
    assert out[3]["content"].startswith(HIDDEN) and len(out[3]["content"]) < 400
    assert commands_in(out)[0].startswith("dong_0 = tinh_toan_rieng(0)\ndong_1") and commands_in(out)[0].endswith("dong_999 = tinh_toan_rieng(999)")


async def test_a_shortened_command_is_not_shortened_again():
    scripts = [f"cat > /tmp/b_{n}.py <<'EOF'\n" + "\n".join(f"x_{n}_{i} = {i}" for i in range(300)) + "\nEOF" for n in range(9)]
    out = await play(FactCompactor(), [shell_turn(f"s{n}", script, "ok" * 900) for n, script in enumerate(scripts)])
    assert [command.count(SHORTENED_MARK) for command in commands_in(out)] == [1] * 6 + [0] * 3
    assert all(command_path(script) in command for script, command in zip(scripts[:6], commands_in(out)))


async def test_old_picture_turns_take_one_line():
    pages = [("don_1.pdf", 1), ("don_2.pdf", 1), ("don_3.pdf", 1), ("bang.png", 1)]
    turns = [view_turn("a", *pages, text="don_1.pdf#1: HS-201 ✓"), shell_turn("b", "ls", "x"), shell_turn("c", "ls /app", "y")]
    out = await play(FactCompactor(), turns)
    assert [call["id"] for call in out[2]["tool_calls"]] == ["a0"] and out[2]["content"] == "don_1.pdf#1: HS-201 ✓"
    assert out[3]["content"].startswith("Loaded image don_1.pdf") and "/app/files/don_{2,3}.pdf p1, /app/files/bang.png" in out[3]["content"]
    assert [message["role"] for message in out[2:]] == ["assistant", "tool", "user", "assistant", "tool", "assistant", "tool"]
    assert turns[0][0]["tool_calls"][3]["id"] == "a3"


async def test_pages_leave_after_two_turns_and_screens_stay():
    compactor, seen = FactCompactor(), []
    messages = start()
    for turn in (view_turn("a", ("don_1.pdf", 1)), *(shell_turn(f"s{n}", "ls", "x") for n in range(3))):
        messages = await compactor.compact_with_llm(messages + turn)
        seen.append(images_in(messages))
    assert seen == [1, 1, 0, 0]
    screen = [reply("g", "gui_action", action="click"), {"role": "tool", "tool_call_id": "g", "content": "ok"}]
    screen.append({"role": "user", "content": [{"type": "text", "text": "[Image from gui_action]"}, {"type": "image_url", "image_url": {"url": png()}}]})
    out = await play(FactCompactor(), [screen, *(shell_turn(f"s{n}", "ls", "x") for n in range(3))])
    assert images_in(out) == 1


async def test_pictures_do_not_push_out_the_text_just_read():
    rules = "Điều 5: dưới 5 triệu thì trưởng phòng duyệt. " * 40
    turns = [shell_turn("r", "cat /app/files/quy_che.txt", rules), view_turn("a", *((f"don_{n}.pdf", 1) for n in range(6)))]
    assert rules in text_in(await play(FactCompactor(), turns))
    later = [shell_turn(f"s{n}", "ls", "x") for n in range(4)]
    assert rules not in text_in(await play(FactCompactor(), [*turns, *later]))


async def test_a_hidden_web_page_keeps_its_title_and_its_form():
    form = "<form method='post' action='/erp'><input type='hidden' name='id' value='T-771'><input name='GUI[TOI]'><textarea name='GUI[NOI_DUNG]'></textarea></form>"
    search = "<form action='/erp'><input name='loc'></form>"
    page = f"<!doctype html>\n<html><head><title>Thư T-771 - Hộp thư</title></head><body>{search}{form}{'<p>Kính gửi</p>' * 90}</body></html>"
    pages = [shell_turn("a", "curl -s http://mail.local/erp?id=T-771", page), shell_turn("b", "curl -s http://mail.local/dai", show_page(page, 9_000))]
    out = await play(small_compactor(), [*pages, *(shell_turn(f"n{n}", "ls", f"dòng {n}\n" * 300) for n in range(5))])
    old = [message["content"] for message in out if str(message.get("content")).startswith("[omitted earlier")]
    assert "head: [exit_code=0] trang Thư T-771 - Hộp thư; form POST /erp | id=T-771 GUI[TOI] GUI[NOI_DUNG] | codes: T-771]" in old[0]
    assert "head: [exit_code=0] trang Thư T-771 - Hộp thư; form POST /erp | id=T-771 GUI[TOI] GUI[NOI_DUNG]" in old[1] and "head: [exit_code=0] dòng 0]" in old[2]
    out = await play(small_compactor(enable_pinned_facts=False), [*pages, *(shell_turn(f"n{n}", "ls", f"dòng {n}\n" * 300) for n in range(5))])
    assert "trang Thư" not in text_in(out)


def send_line(name, about, url="http://mail.local/gui"):
    return f"[send] POST {url} (toi={name}@b.vn, ma={name}): {about}. Trả lời: Thư T-404"


SENT, REFUSED = "ĐÃ LƯU, máy chủ trả 200", "HTTP 400, KHÔNG được lưu"
USE_SEND = "python3 -c \"from webdoc import send; send('http://mail.local/gui', d, method='POST')\""


async def test_a_hidden_answer_still_says_what_was_sent():
    lines = [send_line("HS-201", SENT), send_line("HS-202", REFUSED)]
    stop = " [STOP: 3 web requests in a row failed (404, empty reply or no connection). Dừng đoán địa chỉ.]"
    by_send = [reply("s", command=USE_SEND), {"role": "tool", "tool_call_id": "s", "content": "\n".join([f"[exit_code=0]{stop}", "x " * 600, *lines, "xong"])}]
    curl = "curl -s -X POST -d 'ma=HS-201' http://erp.local/duyet"
    form = "<form method='post' action='/duyet'><input name='ma'></form>"
    page = show_page(f"<html><head><title>Duyệt phiếu</title></head><body><h1>Phiếu đã khoá</h1><p>Hỏi kế toán</p>{form}{'<p>Kính gửi</p>' * 200}</body></html>", 9_000)
    raw = [shell_turn("j", curl, '{"ok": true, "so": "PH-7"}\n' + "chi tiết " * 400), shell_turn("p", curl, f"gửi HS-201\n200\n{page}"), shell_turn("g", "curl -s http://erp.local/duyet", page)]
    later = [shell_turn(f"n{n}", "ls", f"dòng {n}\n" * 300) for n in range(5)]
    saved, json_answer, shown, only_read = [m["content"] for m in await play(small_compactor(), [by_send, *raw, *later]) if m["role"] == "tool"][:4]
    assert saved == "\n".join([f"{HIDDEN}: {len(by_send[1]['content'])} chars | head: [exit_code=0]", *lines, "]"])
    assert '[exit_code=0]\n{"ok": true, "so": "PH-7"}' in json_answer and len(json_answer) < 700
    assert "[exit_code=0]\ngửi HS-201 / 200 / " in shown and " / trang Duyệt phiếu; form POST /duyet | ma / Phiếu đã khoá / Hỏi kế toán / Kính gửi" in shown
    assert shown.count("Kính gửi") == 2
    assert "Phiếu đã khoá" not in only_read
    many = [reply("s", command=USE_SEND), result("s", "\n".join(send_line(f"HS-{n}", SENT) for n in range(200, 230)))]
    out = [m["content"] for m in await play(small_compactor(), [many, *later]) if m["role"] == "tool"]
    assert out[0].count("ĐÃ LƯU") == 8 and out[0].endswith("\n… (+22 lần gửi)\n]")
    out = [m["content"] for m in await play(small_compactor(enable_pinned_facts=False), [by_send, *later]) if m["role"] == "tool"]
    assert out[0].startswith(HIDDEN) and "ĐÃ LƯU" not in out[0]


def test_facts_trust_what_send_says():
    title, unsure = "Lệnh gửi dữ liệu đã thành công (đừng gửi lại)", "Lệnh gửi chưa rõ kết quả hoặc có phần lỗi (xem lại trên hệ thống trước khi gửi tiếp)"

    def rows_of(*bodies, command=USE_SEND):
        shown = facts_of(*(shell_turn(f"s{n}", command, body) for n, body in enumerate(bodies)))
        rows = dict(line[2:].split(": ", 1) for line in shown.splitlines())
        return rows.get(title), rows.get(unsure)

    first, second = send_line("HS-201", SENT), send_line("HS-202", REFUSED)
    assert rows_of(f"{first}\n{second}") == ("POST http://mail.local/gui [HS-201, T-404]", "POST http://mail.local/gui [HS-202, T-404]")
    assert rows_of(second, send_line("HS-202", SENT)) == ("POST http://mail.local/gui [HS-202, T-404]", None)
    assert rows_of(send_line("HS-201", "KHÔNG gửi lại, đúng dữ liệu này đã được lưu lúc 22:41:32"))[0] == "POST http://mail.local/gui [HS-201, T-404]"
    assert rows_of(first, command="python3 /tmp/gui.py") == ("POST http://mail.local/gui [HS-201, T-404]", None)
    shown = facts_of(shell_turn("a", "python3 -c \"from webdoc import get; print(get('http://mail.local/thu?id=M-7').labels)\"", "{'Từ': 'Kho A'}"))
    assert "URL thật đã mở được: http://mail.local: /thu?id=M-7 (ok)" in shown and "Lệnh gửi" not in shown


async def test_a_hidden_result_is_never_hidden_twice():
    codes = "\n".join(f"HO-SO-DU-THAU-GOI-{n:05} dòng dữ liệu" for n in range(400))
    out = await play(small_compactor(), [shell_turn("a", "cat " + "x" * 300, codes), *(big_turn(n) for n in range(5))])
    assert text_in(out).count(HIDDEN) == 5 and f"{HIDDEN}: {len('[exit_code=0]') + 1 + len(codes)} chars" in text_in(out)


def test_facts_keep_the_five_kinds_of_details():
    pdf_check = "for f in tep_01.pdf tep_02.pdf; do echo \"== $f\"; pdftotext -layout /app/files/$f -; done"
    sender = (
        "import urllib.request\nBASE = 'http://mail.local'\n"
        "for ma in ['HS-201', 'HS-202']:\n"
        "    urllib.request.urlopen(urllib.request.Request(BASE + '/mail/send', data=ma.encode(), method='POST'))"
    )
    shown = facts_of(
        shell_turn("a", "cat /app/files/yeu_cau.txt", "HS-201 máy in\nHS-202 máy quét\nKHO-07"),
        shell_turn("b", pdf_check, "== tep_01.pdf\nGiấy phép số 15\n== tep_02.pdf\n\f"),
        shell_turn("c", "curl -s -o /dev/null -w '%{http_code}' http://mail.local/mail/inbox", "200"),
        shell_turn("d", "curl -s -i http://mail.local/api/mail/send", "HTTP/1.1 404 Not Found\n\nkhông có"),
        shell_turn("e", "curl -s http://mail.local/mail/7", '<form method="post" action="/mail/send"><input name="to"><textarea name="body">'),
        shell_turn("f", sender, "đã gửi"),
        shell_turn("g", "python3 /tmp/lam.py > /app/output/ket_qua.json", "x", saved="/tmp/run_shell_ab12/out.txt"),
    )
    rows = dict(line[2:].split(": ", 1) for line in shown.splitlines())
    assert {"HS-201", "HS-202", "KHO-07"} <= set(codes_in(rows["Mã thật đã gặp"]))
    assert rows["Mã thật đã gặp"].startswith("HS-201")
    assert rows["PDF không có lớp chữ (xem bằng inspect_image, đừng pdftotext lại)"] == "tep_02.pdf"
    assert "/mail/inbox (200)" in rows["URL thật đã mở được"]
    assert rows["URL không tồn tại (404, đừng gọi lại)"] == "http://mail.local: /api/mail/send"
    assert rows["Form thật trên trang"] == "POST /mail/send [to body]"
    assert rows["Lệnh gửi dữ liệu đã thành công (đừng gửi lại)"] == "POST http://mail.local/mail/send [HS-201, HS-202]"
    assert rows["File kết quả đã ghi (mở kiểm tra trước khi nộp)"] == "/app/output/ket_qua.json"
    assert "/tmp/run_shell_ab12/out.txt" in rows["Kết quả lệnh đã lưu đủ, đọc lại từ đây"]


@pytest.mark.parametrize(
    "answer",
    [
        {"role": "tool", "tool_call_id": "p", "content": "[HOLD] Kiểm tra lại trước khi gửi"},
        result("p", "HTTP/1.1 500 Internal Server Error"),
        result("p", "curl: (7) Failed to connect", code=7),
    ],
    ids=["held", "server-error", "no-connection"],
)
def test_facts_never_call_an_unsent_request_sent(answer):
    request = reply("p", command="curl -s -i -X POST -d 'ma=HS-201' http://erp.local/duyet")
    assert "Lệnh gửi" not in facts_of([request, answer])


SENDER = (
    "cat > /tmp/gui.py <<'EOF'\nimport json, requests\nBASE = 'http://erp.local'\n"
    "for ma in ('HS-201', 'HS-202'):\n    print(ma, requests.post(BASE + '/duyet', data={'ma': ma}).status_code)\n"
    "json.dump([], open('/app/output/nhat_ky.json', 'w'))\nEOF"
)


@pytest.mark.parametrize(
    ("commands", "title"),
    [
        ([(SENDER, "(no output)", 0)], ""),
        ([(SENDER, "(no output)", 0), ("python3 /tmp/gui.py", "HS-201 200\nHS-202 200", 0)], "Lệnh gửi dữ liệu đã thành công"),
        ([(SENDER + "\npython3 /tmp/gui.py", "HS-201 200\nHS-202 200", 0)], "Lệnh gửi dữ liệu đã thành công"),
        ([(SENDER, "", 0), ("python3 /tmp/gui.py", "HS-201 200\nHS-202 500", 0)], "Lệnh gửi chưa rõ kết quả"),
        ([(SENDER, "", 0), ("python3 /tmp/gui.py", "HS-201 200\nTraceback (most recent call last):", 1)], "Lệnh gửi chưa rõ kết quả"),
    ],
    ids=["only-written", "written-then-run", "in-one-command", "half-failed", "crashed-half-way"],
)
def test_facts_only_count_scripts_that_really_ran(commands, title):
    shown = facts_of(*(shell_turn(f"s{n}", *command) for n, command in enumerate(commands)))
    rows = dict(line[2:].split(": ", 1) for line in shown.splitlines())
    sent = {name: row for name, row in rows.items() if name.startswith("Lệnh gửi")}
    assert [name.startswith(title) for name in sent] == [True] * bool(title)
    assert all(row == "POST http://erp.local/duyet [HS-201, HS-202]" for row in sent.values())
    assert any("nhat_ky.json" in row for name, row in rows.items() if name.startswith("File kết quả")) == (commands[-1][2] == 0 and bool(title))


HELPER = (
    "python3 - <<'PY'\nimport json, urllib.request\nBASE = 'http://shop.local:8080'\n"
    "def call(method, path, body=None):\n    data = json.dumps(body).encode() if body is not None else None\n"
    "    r = urllib.request.Request(BASE + path, data=data, method=method)\n"
    "    try:\n        with urllib.request.urlopen(r) as f: return f.status, f.read().decode()\n"
    "    except urllib.error.HTTPError as e: return e.code, e.read().decode()\n"
)
ADJUST = "print(call('POST', '/api/phieu', {'ma': 'HS-201'}))\nPY"


@pytest.mark.parametrize(
    ("command", "body", "sent", "unsure"),
    [
        (HELPER + "for p in ('/api/me', '/api/kho'):\n    s, t = call('GET', p); print(p, s, t[:90])\nPY", '/api/me 200 {"ten": 1}\n/api/kho 404 {"error": "x"}', "", ""),
        (HELPER + ADJUST, "(400, '{\"error\": \"Không có kho này.\"}')", "", ""),
        (HELPER + ADJUST, "(201, '{\"so\": \"PH-7\"}')", "POST http://shop.local:8080/api/phieu [HS-201]", ""),
        ("curl -s -X POST -d 'ma=HS-201' http://erp.local/duyet", '{"error": "Phiếu đã khóa"}', "", ""),
        ("curl -s -X POST -d 'ma=HS-201' http://erp.local/duyet", '{"ok": true}', "POST http://erp.local/duyet [HS-201]", ""),
        ("curl -s -X POST -d 'ma=HS-201' http://erp.local/duyet", "(no output)", "", "POST http://erp.local/duyet [HS-201]"),
        ("curl -s -d 'ma=HS-201' http://erp.local/duyet", "<html><title>Danh sách</title></html>", "", "POST http://erp.local/duyet [HS-201]"),
        ("python3 -c \"import re; print(re.findall('<form method=\\'post\\'', open('/tmp/a.html').read()), 'http://erp.local/duyet')\"", "[] 200", "", ""),
    ],
    ids=["reads-with-helper", "refused", "accepted", "error-text", "ok-text", "silent", "page", "only-parsing"],
)
def test_facts_need_proof_before_calling_something_sent(command, body, sent, unsure):
    rows = dict(line[2:].split(": ", 1) for line in facts_of(shell_turn("h", command, body)).splitlines())
    assert rows.get("Lệnh gửi dữ liệu đã thành công (đừng gửi lại)", "") == sent
    assert next((row for name, row in rows.items() if name.startswith("Lệnh gửi chưa rõ")), "") == unsure


def test_an_error_answer_is_not_a_working_address():
    shown = facts_of(
        shell_turn("a", "curl -s http://shop.local:8080/api/bao-cao", '{"error": "Không có tài nguyên này."}'),
        shell_turn("b", HELPER + "for p in ('/api/me', '/api/kho', '/api/la'):\n    print(p, *call('GET', p))\nPY", '/api/me 200 {"so_luong": 404}\n/api/kho 403 {"error": "x"}\n/api/la 404 {}'),
        shell_turn("c", "curl -s http://shop.local:8080/api/luong", '{"error": "Bạn không có quyền xem."}'),
    )
    assert "URL thật đã mở được: http://shop.local:8080: /api/me (200), /api/kho (403)" in shown
    assert "URL không tồn tại (404, đừng gọi lại): http://shop.local:8080: /api/bao-cao, /api/la" in shown and "luong" not in shown


def test_a_file_fetched_from_a_real_link_is_a_real_address():
    fetch = "curl -s 'http://mail.local:8080/thu/tep?ten={}' -o /tmp/tep.pdf"
    shown = facts_of(
        shell_turn("a", "curl -s http://mail.local:8080/thu", '<html><a href="/thu/tep?ten=phu_luc.pdf&amp;lan=2#view=FitH">Phụ lục</a></html>'),
        shell_turn("b", fetch.format("phu_luc.pdf&lan=2"), "(no output)"),
        shell_turn("c", fetch.format("doan.pdf"), "(no output)"),
    )
    assert "URL thật đã mở được: http://mail.local:8080: /thu (ok), /thu/tep?ten=phu_luc.pdf&lan=2 (đã tải)" in shown and "doan.pdf" not in shown


def test_many_addresses_that_differ_by_a_number_are_written_short():
    site = "http://shop.local:8080"
    first = [shell_turn(f"a{n}", f"curl -s {site}/quan-ly/phieu-nhap/mo?so=PX-{n}", "ok") for n in (9_700, 9_701)]
    more = [shell_turn(f"b{n}", f"curl -s {site}/quan-ly/phieu-nhap/mo?so=PX-{n}", "ok") for n in range(9_702, 9_720)]
    other = shell_turn("c", f"curl -s {site}/quan-ly/kho", "ok")
    start_of_row = f"- URL thật đã mở được: {site}: /quan-ly/"
    assert f"{start_of_row}phieu-nhap/mo?so=PX-9700 (ok), /quan-ly/phieu-nhap/mo?so=PX-9701 (ok), /quan-ly/kho (ok)" in facts_of(*first, other)
    assert f"{start_of_row}phieu-nhap/mo?so=PX-{{9700..9719}} (ok), /quan-ly/kho (ok)" in facts_of(*first, *more, other)
    assert f"{start_of_row}kho (ok), /quan-ly/phieu-nhap/mo?so=PX-{{9700..9719}} (ok)" in facts_of(*first, other, *more)
    spread = [shell_turn(f"d{n}", f"curl -s {site}/don/DH-{n}", "ok") for n in range(52_001, 52_201, 3)]
    row = next(line for line in facts_of(*spread).splitlines() if "URL thật" in line)
    shown = re.findall(r"DH-\d+", row)
    assert set(shown) <= {f"DH-{n}" for n in range(52_001, 52_201, 3)} and row.endswith(f"DH-52199 (ok), … (+{len(spread) - len(shown)})")


def test_patterns_in_a_script_are_not_addresses():
    script = (
        "import re, urllib.request\nt = urllib.request.urlopen('http://shop.local:8080/kho').read().decode()\n"
        "print(re.findall(r'/kho/(\\w+)', t), re.findall(r'/don/[^\"]+', t))"
    )
    assert "URL thật đã mở được: http://shop.local:8080: /kho (ok)\n" in facts_of(shell_turn("a", script, "['K1', 'K2'] ['/don/7']")) + "\n"


def test_empty_pdfs_are_listed_once_with_their_folder():
    loop = "for f in /app/ho_so/*.pdf; do echo \"== $f\"; pdftotext \"$f\" -; done"
    empty = "".join(f"== /app/ho_so/so_{n}.pdf\n\f" for n in (1, 2, 3)) + "== /app/ho_so/so_4.pdf\nĐiều 1. Hạn mức\n"
    counts = "for f in *.pdf; do echo \"$f: $(pdftotext $f - | wc -c) chars\"; done"
    shown = facts_of(shell_turn("a", counts, "so_1.pdf: 0 chars\nso_4.pdf: 0 chars"), shell_turn("b", loop, empty), shell_turn("c", counts, "so_2.pdf: 0 chars"))
    assert shown == "- PDF không có lớp chữ (xem bằng inspect_image, đừng pdftotext lại): /app/ho_so/: so_{1..3}.pdf"


def test_a_not_found_page_without_a_status_is_not_a_real_address():
    page = "<!doctype html><html><head><title>Không tìm thấy - Kho</title></head></html>"
    shown = facts_of(
        shell_turn("a", "curl -s http://erp.local:8080/bao_cao", page),
        shell_turn("b", "curl -s http://erp.local:8080/kho", "<html><head><title>Kho</title></head></html>"),
    )
    assert "URL không tồn tại (404, đừng gọi lại): http://erp.local:8080: /bao_cao" in shown
    assert "URL thật đã mở được: http://erp.local:8080: /kho (ok)" in shown


def test_reading_a_result_is_not_writing_it():
    shown = facts_of(shell_turn("r", "test -f /app/output/a.csv || echo chưa có", "chưa có"), shell_turn("w", "cp /tmp/b.csv /app/output/b.csv", ""))
    row = next(line for line in shown.splitlines() if "File kết quả" in line)
    assert "b.csv" in row and "a.csv" not in row
    answer = "cat > /app/output/tra_loi.json << 'EOF'\n{\"ma\": [\"HS-201\"]}\nEOF"
    assert "File kết quả đã ghi (mở kiểm tra trước khi nộp): /app/output/tra_loi.json" in facts_of(shell_turn("c", answer, "(no output)"))


def test_facts_stay_small_and_ignore_broken_input():
    turns = [
        shell_turn(f"n{n}", f"cat /app/files/tep_{n}.txt", f"HS-{n} KHO-{n} MA{n}X", saved=f"/tmp/run_shell_{n}/out.txt", text=f"tep_{n}.pdf: số HS-{n}")
        for n in range(400)
    ]
    shown = facts_of([{"role": "assistant", "tool_calls": [None]}, {"role": "tool", "content": 5}, {}], *turns)
    assert len(shown) <= MAX_FACTS_CHARS
    assert "/tmp/run_shell_399/out.txt" in shown and "(+" in shown


def test_facts_keep_every_page_note_of_a_long_scan():
    pages = [(file, page) for file in range(1, 27) for page in range(1, 6)]
    notes = [f"- `phieu_{file:02}.pdf#page={page}`: HS-{file}{page}, đạt, 0{page}/05/2025" for file, page in pages]
    plan = "Tiếp theo tôi sẽ đọc phieu_01.pdf"
    texts = ["\n".join(notes[n : n + 8]) for n in range(0, len(notes), 8)]
    turns = [shell_turn(f"v{n}", "true", "", text=text) for n, text in enumerate([*texts, plan])]
    shown = facts_of(*turns)
    row = next(line for line in shown.splitlines() if line.startswith("- Ghi chú"))
    assert all(f"#{page} HS-{file}{page}, đạt" in row for file, page in pages)
    assert row.count("phieu_") == 26 and "Tiếp theo" not in row


def test_the_lines_under_a_file_name_belong_to_that_file():
    text = (
        "Tôi đã xem xong. Từ ảnh to_trinh.pdf#2, tôi thấy:\n\n- HS-201: đổi cổng 7070 sang 7171 (Lan)\n- HS-202: hủy ✗\n\n"
        "Theo quyet_dinh.png, Lan còn thẩm quyền đến 31/12/2026. Bây giờ tôi cần xem to_trinh.pdf.\n"
        "**bang_kho.png**\n| Kho | Tồn |\n|---|---|\n| KHO-07 | 15 |\n\nTôi cần xem tiếp to_trinh.pdf để biết:\n1. Ai duyệt HS-202\n"
    )
    views = view_turn("a", ("to_trinh.pdf", 1), ("to_trinh.pdf", 2), ("quyet_dinh.png", 1), ("bang_kho.png", 1))
    expected = {
        "bang_kho.png": "Kho | Tồn; KHO-07 | 15",
        "quyet_dinh.png": "Theo quyet_dinh.png, Lan còn thẩm quyền đến 31/12/2026.",
        "to_trinh.pdf": "#2 HS-201: đổi cổng 7070 sang 7171 (Lan); HS-202: hủy ✗",
    }
    assert notes_of(views, shell_turn("b", "true", "", text=text)) == expected
    poorer = "to_trinh.pdf#2: HS-202 ✗\nsvc.env: cổng 7070\nVậy tôi ghi HS-201 vào svc.env là xong\nket_qua.json: HS-201"
    assert notes_of(views, shell_turn("b", "true", "", text=text), shell_turn("c", "true", "", text=poorer)) == expected | {"svc.env": "cổng 7070"}


def test_short_names_in_notes_point_to_the_right_page():
    views = view_turn("a", *((f"phieu_{n:02}.pdf", 5) for n in (1, 2, 3, 15)), ("tl_7.pdf", 1), ("tl_7.pdf", 3))
    text = (
        "- #15: HS-201 ✓\n- Phiếu #15#4: chỉ là ghi chú\n- **#01, #02 và #03**: hết hạn ✗\n- tl_7#3: 12 dòng\n- tl_7: giấy phép\n"
        "- #9: không có\n- Trang 1: bìa\n- Điều 2: hạn mức"
    )
    assert notes_of(views, shell_turn("b", "true", "", text=text)) == {
        "phieu_15.pdf": "#5 HS-201 ✓; #4 chỉ là ghi chú",
        "phieu_{01..03}.pdf #5": "hết hạn ✗",
        "tl_7.pdf": "#3 12 dòng; giấy phép",
    }


def test_a_reply_without_file_names_belongs_to_the_page_just_opened():
    text = (
        "Tôi đã đọc được công văn với các điểm sau:\n- **Ngày mở thầu**: 07/03/2031\n- Bản nháp bị loại và **không** kê khai\n\n"
        "Hạn tối thiểu: 21/04/2031\n\nBây giờ tôi cần xem các phiếu. Theo tóm tắt thì HS-201 = DV-15\n\nHS-202 = DV-16"
    )
    expected = "#1 Tôi đã đọc được công văn với các điểm sau: Ngày mở thầu: 07/03/2031; Bản nháp bị loại và không kê khai; Hạn tối thiểu: 21/04/2031"
    notes = notes_of(view_turn("a", ("cong_van.pdf", 1)), shell_turn("b", "true", "", text=text))
    assert notes == {"cong_van.pdf": expected}
    pages = view_turn("a", ("tl_1.pdf", 2), ("tl_2.pdf", 2), ("tl_4.pdf", 2))
    assert notes_of(pages, shell_turn("b", "true", "", text="Trang 2 chỉ ghi nơi lưu trữ.")) == {"tl_{1,2,4}.pdf #2": "Trang 2 chỉ ghi nơi lưu trữ."}
    text = "Tôi thấy các file tiếp theo:\n- `tl_1.pdf`: giấy phép\n- `tl_2.pdf`: biên bản\n\nTiếp tục xem các file còn lại:"
    assert notes_of(pages, shell_turn("b", "true", "", text=text)) == {"tl_1.pdf": "#2 giấy phép", "tl_2.pdf": "#2 biên bản"}


def test_notes_grow_but_never_repeat_or_overflow():
    rows = [f"- dòng {n}: HS-{n}, số lượng {n * 7}, đơn giá {n * 1_000}" for n in range(60)]
    text = "\n".join(["bang_gia.png:", *rows, *rows])
    note = notes_of(view_turn("a", ("bang_gia.png", 1)), shell_turn("b", "true", "", text=text))["bang_gia.png"]
    assert 1_300 < len(note) < 1_700 and note.count("; ") == len(set(note.split("; "))) - 1


def test_long_name_lists_are_written_short():
    names = ["a_03.pdf", "a_01.pdf", "a_02.pdf", "b.txt", "c_9.pdf", "c_11.pdf", "d_1.pdf", "d_2.pdf", "e.pdf", "e2.pdf", "f"]
    assert short_names((name, "") for name in names) == [
        "a_{01..03}.pdf", "b.txt", "c_{9,11}.pdf", "d_{1,2}.pdf", "e{,2}.pdf", "f",
    ]
    assert short_names((f"a_{n:02}.pdf", "") for n in (23, 2, 3, 4, 16, 15, 5)) == ["a_{02..05,15,16,23}.pdf"]
    assert long_names("a_{02..04,15,16,23}.pdf") == [f"a_{n:02}.pdf" for n in (2, 3, 4, 15, 16, 23)]
    assert short_names([("a_1.pdf", "p1"), ("a_2.pdf", "p2")]) == ["a_1.pdf p1", "a_2.pdf p2"]
    assert sorted(sum(map(long_names, short_names((name, "") for name in names)), [])) == sorted(names)


def test_codes_are_never_cut_and_hidden_groups_are_counted():
    few = [f"KH-{number}" for number in range(301, 341)]
    many = [f"{first}{second}-{number}" for first in "BKLMNPQRSTVX" for second in "BKLMN" for number in range(5_501, 5_521)]
    rows = [facts_of(shell_turn("a", "cat /app/files/a.txt", " ".join(codes))).splitlines()[0] for codes in (few, few + many)]
    assert rows[0] == f"- Mã thật đã gặp: {', '.join(few)}"
    shown = codes_in(rows[1])
    assert "KH-301" in shown and set(shown) <= {*few, *many} and len(rows[1]) < 1_200
    groups = {code.partition("-")[0] for code in shown}
    assert rows[1].endswith(f" | … (+{61 - len(groups)} loại mã)")


def test_codes_skip_words_that_only_look_like_codes():
    assert codes_in("UTF-8 HTTP/1.1 SHA256 DIV/0 A12 CP1252 TCVN3 xin HS-201/KD GTGT-0012 ?H-110") == ["HS-201/KD", "GTGT-0012"]


TREE = """Cây thư mục /app:
/app/ (0 files, 2 dirs)
/app/files/ (31 files, 0 dirs)
  bang_khoa, ban_2.png (23 KB)
  bang_quyen.png (33 KB)
  phieu_{01..26}.pdf (26 files, 41 KB - 44 KB)
  quy_che.txt (2 KB, not UTF-8)
  ... +2 more files
/app/output/ (1 files, 0 dirs)
  mau.png (1 KB)
Skills có thể nạp qua `load_skill`: [a.png]
PDF chỉ là ảnh scan (xem bằng inspect_image): /app/files/phieu_{01..26}.pdf (1 trang/file)
"""


async def test_pictures_never_opened_and_codes_left_out_are_named_before_the_end():
    messages = [{"role": "system", "content": "Quy tắc"}, {"role": "user", "content": TASK + TREE}]
    compactor = FactCompactor()
    report = "[finish_verify ok=True]\nOUTPUT_FILES=1\nCODES=HS-{201..203}, KHO-07\nVERIFY_OK"
    pages = [(f"phieu_{n:02}.pdf", 1) for n in range(1, 26)]
    turns = [
        view_turn("a", *pages, ("bang_quyen.png", 1)),
        shell_turn("b", "cat /app/files/so.txt", "HS-201 HS-202 HS-203 HS-204 KHO-07 KHO-08 DV-01 DV-02"),
        [reply("f", "finish_task", summary="xong"), {"role": "tool", "tool_call_id": "f", "content": report}],
    ]
    for turn in turns:
        messages = await compactor.compact_with_llm(messages + turn)
    shown = messages[-1]["content"]
    assert shown.startswith(report) and turns[2][1]["content"] == report
    assert "chưa mở lần nào: /app/files/: bang_khoa, ban_2.png, phieu_26.pdf p1. " in shown
    assert "không có trong file kết quả: HS-204. " in shown and "KHO-08" not in shown and "DV-0" not in shown
    messages = await compactor.compact_with_llm(messages + view_turn("c", ("phieu_26.pdf", 1), ("bang_khoa, ban_2.png", 1)))
    messages = await compactor.compact_with_llm(messages + [reply("g", "finish_task", summary="xong"), {**turns[2][1], "tool_call_id": "g"}])
    assert "chưa mở lần nào" not in messages[-1]["content"] and "HS-204" in messages[-1]["content"]


async def test_pictures_never_opened_are_named_at_the_first_write():
    messages = [{"role": "system", "content": "Quy tắc"}, {"role": "user", "content": TASK + TREE}]
    compactor, answers = FactCompactor(), []
    turns = [
        view_turn("a", *((f"phieu_{n:02}.pdf", 1) for n in range(1, 27))),
        shell_turn("b", "cat /app/files/so.txt", "HS-201"),
        shell_turn("c", "echo 1 > /app/output/ket_qua.json", "ok"),
        shell_turn("d", "echo 2 > /app/output/ket_qua.json", "ok"),
    ]
    for turn in turns:
        messages = await compactor.compact_with_llm(messages + turn)
        answers.append(text_in(messages[-1:]))
    assert ["chưa mở lần nào: /app/files/: bang_khoa, ban_2.png, bang_quyen.png." in answer for answer in answers] == [False, False, True, False]


async def test_nothing_is_added_before_the_end_when_nothing_was_missed():
    report = {"role": "tool", "tool_call_id": "f", "content": "[finish_verify ok=True]\nCODES=HS-{201..203}\nVERIFY_OK"}
    turns = [shell_turn("a", "cat /app/files/so.txt", "HS-201 HS-202 HS-203"), [reply("f", "finish_task", summary="xong"), report]]
    assert (await play(FactCompactor(), turns))[-1]["content"] == report["content"]
    turns[0] = shell_turn("a", "cat /app/files/so.txt", "HS-201 HS-202 HS-203 HS-204")
    assert "HS-204" in (await play(FactCompactor(), turns))[-1]["content"]
    assert (await play(FactCompactor(enable_pinned_facts=False), turns))[-1]["content"] == report["content"]


def results(name="bang.csv", rows=("PX-01,1200000", "PX-02,3400000")):
    listed = "\n".join(rows)
    return f"[Đang có trong /app/output: {name} (90 byte)]\nNội dung thật trong file lúc này, không cần in lại:\n{name}:\n{listed}\n[hết /app/output]"


def write_turn(call_id, view, command="python3 /tmp/tinh.py", body="đã ghi"):
    return shell_turn(call_id, command, f"{body}\n{view}")


async def test_the_newest_results_stay_visible_and_older_ones_leave():
    old, new = results(rows=["PX-01,111111"]), results()
    turns = [write_turn("w1", old), write_turn("w2", new, body="nhật ký dài " * 300), *[shell_turn(f"r{n}", f"cat a_{n}", "x" * 50) for n in range(7)]]
    out = await play(FactCompactor(), turns)
    assert text_in(out).count("PX-02,3400000") == 1 and "111111" not in text_in(out)
    holder = next(message["content"] for message in out if message.get("tool_call_id") == "w2")
    assert holder.startswith(HIDDEN) and holder.endswith(f"\n{new}")
    assert next(message["content"] for message in out if message.get("tool_call_id") == "w1") == "[exit_code=0]\nđã ghi"


async def test_results_already_on_screen_are_not_repeated():
    view, title = results(), results().partition("\n")[0]
    printed = "mã,tiền\nPX-01,1200000\nPX-02,3400000\n" + "ghi chú " * 150
    out = await play(FactCompactor(), [write_turn("w", view, body=printed)])
    assert out[-1]["content"] == f"[exit_code=0]\n{printed}\n{title}"
    out = await play(FactCompactor(), [write_turn("w", view, body=printed), *[shell_turn(f"r{n}", f"cat a_{n}", "x") for n in range(5)]])
    assert next(message["content"] for message in out if message.get("tool_call_id") == "w").endswith(f"\n{view}")
    typed = "cat > /app/output/bang.csv <<'EOF'\nPX-01,1200000\nPX-02,3400000\nEOF"
    out = await play(FactCompactor(), [write_turn("w", view, typed, "(no output)")])
    assert out[-1]["content"] == f"[exit_code=0]\n(no output)\n{title}"


async def test_results_outlive_a_summary_and_give_way_to_newer_ones():
    async def summarizer(prompt):
        prompts.append(prompt)
        return "ĐÃ XONG: đã ghi bảng"

    prompts, compactor = [], small_compactor()
    messages = await play(compactor, [write_turn("w", results()), *map(big_turn, range(5))], summarizer)
    assert compactor.llm_summary_count == 1 and all(message.get("tool_call_id") != "w" for message in messages)
    assert "PX-02,3400000" in prompts[0] and messages[1]["content"].count("PX-02,3400000") == 1
    messages = await compactor.compact_with_llm(messages + write_turn("w2", results(rows=["PX-03,5600000"])), summarizer=summarizer)
    assert "PX-02" not in messages[1]["content"].partition("[/PINNED FACTS]")[0].partition("Nội dung thật")[2]
    assert messages[-1]["content"].endswith(results(rows=["PX-03,5600000"]))


async def test_results_need_no_pinned_facts():
    async def summarizer(_text):
        return "ĐÃ XONG: đã ghi bảng"

    compactor = small_compactor(enable_pinned_facts=False)
    messages = await play(compactor, [write_turn("w", results()), *map(big_turn, range(5))], summarizer)
    assert messages[1]["content"].count("PX-02,3400000") == 1
    messages = await compactor.compact_with_llm(messages + write_turn("w2", results(rows=["PX-03,5600000"])))
    assert "PX-02" not in text_in(messages) and "[PINNED FACTS]" not in messages[1]["content"]


async def test_checking_without_end_gets_two_reminders():
    compactor, seen = FactCompactor(), []
    messages = start()
    turns = [write_turn("w", results()), *[shell_turn(f"r{n}", f"python3 -c 'print({n})'", str(n)) for n in range(13)]]
    turns += [write_turn("w2", results(rows=["PX-03,5600000"])), *[shell_turn(f"s{n}", f"sed -n {n}p a", str(n)) for n in range(4)]]
    turns += [shell_turn("web", "curl http://erp.local/a", "ok"), *[shell_turn(f"t{n}", f"sed -n {n}p a", str(n)) for n in range(5)]]
    for turn in turns:
        messages = await compactor.compact_with_llm(messages + turn)
        seen.append(messages[-1]["content"].partition("[Đã ")[2][:2])
    assert [n for n, text in enumerate(seen) if text] == [6, 12] and (seen[6], seen[12]) == ("6 ", "12")


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("python3 - <<'EOF'\ncong = luong * ngay / 22\nopen('/app/output/a.csv', 'w').write(str(cong))\nEOF", True),
        ("cp /app/files/a.csv /app/output/a.csv", False),
    ],
)
async def test_scripts_that_compute_are_compared_with_the_rules(command, expected):
    copied = shell_turn("c", "cp /app/files/mau.csv /app/output/mau.csv", "ok")
    out = await play(FactCompactor(), [copied, shell_turn("a", command, "ok"), shell_turn("b", command + " ", "ok")])
    assert text_in(out).count("Soát công thức trước khi nộp") == expected
    assert ("Soát công thức" in str(out[5]["content"])) == expected


def test_short_names_after_cd_count_as_full_paths():
    facts, tried = PinnedFacts(TASK + TREE), []
    for turn in (
        shell_turn("a", "cd /app/files && pdftotext phieu_03.pdf - | head", ""),
        shell_turn("b", "cd '/app/files'; cat quy_che.txt; cat la_lam.txt", "Điều 1"),
        shell_turn("c", "cd /app && python3 /tmp/lam.py files/bang_quyen.png > output/ket_qua.json", "(no output)"),
    ):
        for message in turn:
            facts.observe(message)
        tried += facts.tried
    assert tried == list(facts.scans) == ["/app/files/phieu_03.pdf"]
    assert list(facts.read) == ["/app/files/phieu_03.pdf", "/app/files/quy_che.txt", "/app/files/bang_quyen.png"]
    assert list(facts.written) == ["/app/output/ket_qua.json"]


def test_every_saved_output_keeps_its_path():
    turns = [shell_turn(f"s{n}", f"bash /tmp/cmd_{n}_ab.sh", f"Kết quả {n}: {'x' * 80}", saved=f"/tmp/run_shell_{n}_ab12.txt") for n in range(30)]
    page = shell_turn("h", "curl -s http://shop.local:8080/kho", "<!doctype html><html><title>Kho</title>", saved="/tmp/run_shell_30_ab12.txt")
    row = next(line for line in facts_of(*turns, page).splitlines() if line.startswith("- Kết quả lệnh"))
    assert all(f"/tmp/run_shell_{n}_ab12.txt" in row for n in range(31)) and len(row) < 1_700
    assert row.endswith("/tmp/run_shell_30_ab12.txt (/kho)")
    assert "(Kết quả 29: x" in row and "/tmp/run_shell_0_ab12.txt, " in row and "cmd_" not in row


async def test_the_summary_request_leaves_out_skills_and_repeats():
    requests = []

    async def summarizer(text):
        requests.append(text)
        return "ĐÃ XONG: đọc quy chế."

    rules = "\n".join(f"Điều {number}. Hạn mức {number} triệu đồng." for number in range(100))
    skill = {"role": "tool", "tool_call_id": "s", "content": "# Skill: `web` — Trang web\n" + "Không đoán URL. " * 200}
    turns = [[reply("s", "load_skill", skill="web"), skill], shell_turn("a", "cat /app/files/quy_che.txt", rules)]
    turns += [shell_turn("b", "head -200 /app/files/quy_che.txt", rules), *(big_turn(number, 2_400) for number in range(8))]
    await play(small_compactor(), turns, summarizer)
    assert "tool: # Skill: `web` — Trang web\n--- Turn 2 ---" in requests[0] and "Không đoán URL" not in requests[0]
    assert requests[0].count("Điều 50. ") == 1 and "tool: [exit_code=0]\n[giống hệt kết quả ở Turn 2]\n" in requests[0]


async def test_facts_outlive_a_summary_that_invents_things():
    requests = []

    async def summarizer(text):
        requests.append(text)
        return "ĐÃ XONG: đã đọc tep_99.pdf, gửi HS-999 qua http://mail.local/api/gui. Tiếp theo: /app/output/ket_qua.json"

    compactor = small_compactor()
    turns = [shell_turn("k", "cat /app/files/yeu_cau.txt", "HS-201 cần máy in " + "chi tiết " * 300)]
    turns += [big_turn(n) for n in range(5)]
    messages = await play(compactor, turns, summarizer)
    assert len(requests) == 1
    first = messages[1]["content"]
    assert first.index("[PINNED FACTS]") < first.index("[WORKING SCRATCHPAD]")
    warning = next(line for line in first.splitlines() if line.startswith("CẢNH BÁO"))
    assert all(name in warning for name in ("tep_99.pdf", "HS-999", "http://mail.local/api/gui"))
    assert "ket_qua.json" not in warning
    assert "chi tiết chi tiết" in requests[0]

    messages += shell_turn("z", "cat /app/files/bo_sung.txt", "HS-777")
    messages = await compactor.compact_with_llm(messages, summarizer=summarizer)
    assert messages[1]["content"].count("[PINNED FACTS]") == 1
    assert "HS-777" in messages[1]["content"].partition("[/PINNED FACTS]")[0]


async def test_a_summary_cannot_pair_codes_that_never_met():
    async def summarizer(_text):
        return (
            "- HS-201 tương ứng với DV-15 (svc.env). Đã đọc HS-201, KHO-07 và DV-15\n- HS-202 thuộc KHO-07; 1. HS-201 = DV-15, HS-202 = DV-16\n"
            "- HS-201 (đã hủy), DV-15 còn hạn\n- HS-201 → HS-202"
        )

    turns = [shell_turn("k", "cat /app/files/kho.txt", "HS-202 KHO-07 " * 300), shell_turn("d", "cat /app/files/dv.txt", "DV-15 DV-16 " * 300)]
    compactor = small_compactor()
    messages = await play(compactor, [*turns, *(big_turn(n) for n in range(5))], summarizer)
    lines = messages[1]["content"].partition("[WORKING SCRATCHPAD]\n")[2].splitlines()
    dropped = "[đã bỏ một ý: chưa có tài liệu hay kết quả nào ghép"
    assert lines[0] == f"- {dropped} HS-201 với DV-15]. Đã đọc HS-201, KHO-07 và DV-15"
    assert lines[1] == f"- HS-202 thuộc KHO-07; 1. {dropped} HS-201 với DV-15, HS-202 với DV-16]"
    assert lines[2:4] == ["- HS-201 (đã hủy), DV-15 còn hạn", "- HS-201 → HS-202"]
    assert compactor.take_events()[0][1]["invented_links"] == ["HS-201 với DV-15", "HS-201 với DV-15", "HS-202 với DV-16"]
    assert "HS-201/DV-15" not in facts_of(shell_turn("a", "ls", "HS-201"), *turns, shell_turn("e", "ls", "", text="Ghép HS-201/DV-15"))


async def test_true_names_in_a_summary_are_not_doubted():
    answer = (
        "- M-977: đơn DDK-X-913 của KH-918\n- Tính lương NV801-NV812 theo /app/files/phu_luc.pdf, lưu /tmp/DN-9187.pdf\n"
        "- Còn NV801-NV899 và /app/files/phu_luc_9.pdf"
    )

    async def summarizer(_text):
        return answer

    turns = [
        shell_turn("m", "python3 doc_thu.py", "['M-977', 'Đặt bổ sung vật tư', 'DDK-X-913.pdf']\n" + "thư " * 900),
        shell_turn("d", "cd /app/files && pdftotext phu_luc.pdf - && cat don.txt", "DDK-X-913 KH-918\nNV801 NV812 " + "dòng " * 900),
        shell_turn("t", "for d in DN-9187; do curl -s -o /tmp/$d.pdf http://erp.local/tep/$d; done; ls /tmp", "DN-9187.pdf"),
    ]
    compactor = small_compactor()
    messages = await play(compactor, [*turns, *(big_turn(n) for n in range(5))], summarizer)
    summary = messages[1]["content"].partition("[WORKING SCRATCHPAD]\n")[2].partition("\n[/WORKING SCRATCHPAD]")[0]
    warning = "CẢNH BÁO: chưa từng thấy trong lịch sử thật, phải kiểm tra trước khi dùng: /app/files/phu_luc_9.pdf, NV801-NV899"
    assert summary == f"{answer}\n{warning}" and compactor.take_events()[0][1]["invented_links"] == []


async def test_a_summary_that_keeps_talking_is_refused():
    answers = ["Tôi sẽ gửi thư ngay.\n\n| calls=run_shell({\"command\": \"curl -d a=1 http://mail.local\"})", 'ĐÃ XONG: đọc sổ.\nCÒN LẠI: ghi file\n```json\n{"het_han": ["HS-201"']
    asked = []

    async def summarizer(text):
        asked.append(text)
        return answers[min(len(asked), len(answers)) - 1]

    compactor, messages = small_compactor(), start()
    for number in range(12):
        messages = await compactor.compact_with_llm(messages + big_turn(number), summarizer=summarizer)
        if len(asked) == 1:
            assert "[WORKING SCRATCHPAD]" not in messages[1]["content"] and "[PINNED FACTS]" in messages[1]["content"]
    events = compactor.take_events()
    assert events[0][1] == {"event": "context_compaction_failed"} and answers[0] in events[0][0]
    assert events[1][1]["event"] == "context_compaction" and compactor.llm_summary_count == len(asked) - 1
    assert "CÒN LẠI: ghi file\n[đã bỏ đáp án viết sẵn" in messages[1]["content"] and "het_han" not in messages[1]["content"]
    assert all(text.rstrip().endswith("không quyết định thay.") and "ĐÃ XONG" in text.splitlines()[-1] for text in asked)


async def test_pinned_facts_can_be_switched_off():
    async def summarizer(_text):
        return "tóm tắt"

    turns = [shell_turn("k", "ls", "HS-201 " * 400), *(big_turn(n) for n in range(5))]
    out = await play(small_compactor(enable_pinned_facts=False), turns, summarizer)
    assert "[WORKING SCRATCHPAD]\ntóm tắt" in out[1]["content"]
    assert "PINNED FACTS" not in text_in(out) and "| codes:" not in text_in(out)


async def test_a_broken_summary_model_is_not_asked_every_turn():
    asked = []

    async def broken(_text):
        asked.append(number)
        raise TimeoutError("sk-khong-duoc-ghi")

    compactor, messages = small_compactor(), start()
    for number in range(20):
        messages = await compactor.compact_with_llm(messages + big_turn(number), summarizer=broken)
    assert len(asked) >= 3 and all(b - a >= MIN_TURNS_BETWEEN_SUMMARIES for a, b in zip(asked, asked[1:]))
    failure = ("Context compaction failed: TimeoutError", {"event": "context_compaction_failed"})
    assert compactor.take_events() == [failure] * len(asked)
    assert compactor.take_events() == [] and compactor.llm_summary_count == 0
    assert "[PINNED FACTS]" in messages[1]["content"] and "[WORKING SCRATCHPAD]" not in messages[1]["content"]


async def test_the_limit_falls_as_tokens_are_spent():
    compactor = FactCompactor(token_budget=700_000)
    assert compactor._limit() == 24_000
    messages = start()
    for _ in range(20):
        messages = await compactor.compact_with_llm(messages, last_prompt_tokens=20_000)
    assert 16_000 <= compactor._limit() < 24_000
    await compactor.compact_with_llm(start())
    assert compactor._limit() == 24_000


@pytest.mark.parametrize("seed", range(12))
async def test_any_conversation_stays_valid_and_small(seed):
    rng = random.Random(seed)

    async def summarizer(_text):
        return "tóm tắt " * 60

    compactor = FactCompactor()
    messages, written = start(), []
    for step in range(40):
        count = rng.randint(1, 6)
        if rng.random() < 0.4:
            turn = view_turn("v", *((f"don_{rng.randint(1, 30)}.pdf", rng.randint(1, 3)) for _ in range(count)), text="don_1.pdf#1: HS-201")
        else:
            turn = batch(count, rng.choice((20, 900, 7_000)), images=rng.random() < 0.4)
        for message in turn[1 : count + 1]:
            message["tool_call_id"] = f"{step}-{message['tool_call_id']}"
        turn[0]["tool_calls"] = [{**call, "id": f"{step}-{call['id']}"} for call in turn[0]["tool_calls"]]
        if rng.random() < 0.3:
            turn.append({"role": "user", "content": "Nhắc: còn ít thời gian"})
        if rng.random() < 0.2:
            written.append(f"KQ-{step:03}")
            turn[count]["content"] += "\n" + results(rows=[f"{written[-1]},{number}" for number in range(rng.choice((2, 60)))])
        newest = text_in(turn)
        messages = await compactor.compact_with_llm(messages + turn, summarizer=summarizer)

        assert [message["role"] for message in messages[:3]] == ["system", "user", "assistant"]
        waiting = []
        for message in messages[2:]:
            if message["role"] == "tool":
                assert waiting and message["tool_call_id"] == waiting.pop(0)
                continue
            assert not waiting
            waiting = [call["id"] for call in message.get("tool_calls", [])]
        assert not waiting
        kept = text_in(messages[-len(turn) :])
        assert re.findall(r"kết quả \d", kept) == re.findall(r"kết quả \d", newest) and HIDDEN not in kept
        assert [code in text_in(messages) for code in written] == [False] * (len(written) - 1) + [True] * bool(written)
        assert estimate_messages_tokens(messages) < 24_000 + estimate_messages_tokens(turn)


class ScriptedLLM:
    def __init__(self, steps):
        self.steps = steps
        self.calls = []
        self.registry = SimpleNamespace(flash="nhom/v-flash", swift="nhom/v-swift", pro="nhom/v-pro")

    async def chat_completion(self, tier, messages, **options):
        self.calls.append((tier, json.loads(json.dumps(messages))))
        text, calls = "", []
        if tier == "flash":
            text = "ĐÃ XONG: đọc sổ, giữ mã HS-201. CÒN LẠI: ghi /app/output/ket_qua.json"
        else:
            text = "suy luận " * 280
            number = sum(used != "flash" for used, _ in self.calls)
            name, arguments = "run_shell", {"command": f"cat /app/files/so_{number}.txt"}
            if number > self.steps:
                name, arguments = "finish_task", {"summary": "xong"}
            calls = [SimpleNamespace(id=f"c{number}", function=SimpleNamespace(name=name, arguments=json.dumps(arguments)))]
        message = SimpleNamespace(content=text, tool_calls=calls, reasoning_content=None)
        usage = SimpleNamespace(prompt_tokens=estimate_messages_tokens(messages), completion_tokens=20, prompt_tokens_details=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="tool_calls")], usage=usage)


class ScriptedTools:
    async def run(self, env, command, timeout_sec=60):
        return ToolResult(output=f"[exit_code=0]\n{command[-20:]} HS-201 " + "số liệu " * 700)

    async def verify_outputs(self, env, summary, read_only_dirs=()):
        return ToolResult(output="[finish_verify ok=True]\nVERIFY_OK")

    async def inspect(self, env):
        return BootstrapInfo("/app", "/app/files", False, False, False, "none", (), {}, "cwd=/app | gui_mode=none")


async def run_agent(folder, env, **options):
    llm, tools = ScriptedLLM(steps=24), ScriptedTools()
    context = SimpleNamespace(n_input_tokens=0, n_output_tokens=0, n_cache_tokens=0, metadata={})
    agent = VNPTAgent(logs_dir=folder, llm_client=llm, bootstrapper=tools, shell_tool=tools, verifier=tools, **options)
    await agent.run("Xử lý HS-201 trong /app/files", env, context)
    return llm, json.loads((folder / "trajectory.json").read_text(encoding="utf-8"))


async def test_every_summary_is_saved_in_the_trajectory(tmp_path, mock_env):
    llm, saved = await run_agent(tmp_path, mock_env)
    summaries = [step for step in saved["steps"] if step.get("extra", {}).get("event") == "context_compaction"]
    asked = sum(tier == "flash" for tier, _ in llm.calls)
    assert asked >= 1 and len(summaries) == asked
    assert saved["final_metrics"]["extra"]["llm_summary_count"] == asked
    assert saved["final_metrics"]["extra"]["compaction_count"] == asked
    assert all(step["source"] == "system" and "metrics" not in step for step in summaries)
    assert "[WORKING SCRATCHPAD]\nĐÃ XONG: đọc sổ, giữ mã HS-201" in summaries[0]["message"]
    assert "[PINNED FACTS]" in summaries[0]["message"]
    assert [step["step_id"] for step in saved["steps"]] == list(range(1, len(saved["steps"]) + 1))
    last_prompt = llm.calls[-1][1][1]["content"]
    assert "[PINNED FACTS]" in last_prompt and "[WORKING SCRATCHPAD]" in last_prompt

    try:
        from harbor.utils.trajectory_validator import TrajectoryValidator
    except ImportError:
        return
    validator = TrajectoryValidator()
    assert validator.validate(tmp_path / "trajectory.json", validate_images=False), validator.get_errors()


async def test_the_agent_can_switch_pinned_facts_off(tmp_path, mock_env):
    llm, saved = await run_agent(tmp_path, mock_env, enable_pinned_facts=False)
    assert any(tier == "flash" for tier, _ in llm.calls)
    assert "[/PINNED FACTS]" not in text_in([messages for tier, messages in llm.calls if tier != "flash"])
    assert "[WORKING SCRATCHPAD]" in text_in(saved["steps"])


@pytest.mark.parametrize(("limit", "finished"), [(3, True), (0, False)], ids=["few-images", "always-refused"])
async def test_the_run_goes_on_when_the_model_limits_images(tmp_path, mock_env, limit, finished):
    class PickyLLM(ScriptedLLM):
        async def chat_completion(self, tier, messages, **options):
            if images_in(messages) > limit:
                refusal = httpx.Response(400, request=httpx.Request("POST", "http://api"))
                raise openai.BadRequestError("At most 3 image(s) may be provided", response=refusal, body=None)
            answer = await super().chat_completion(tier, messages, **options)
            if len(self.calls) == 1:
                calls = [
                    SimpleNamespace(id=f"i{n}", function=SimpleNamespace(name="inspect_image", arguments=json.dumps({"path": f"/app/files/{n}.png"})))
                    for n in range(8)
                ]
                answer.choices[0].message.tool_calls = calls
            return answer

    class Eyes(ScriptedTools):
        async def inspect_image(self, env, path, **_options):
            image = ImagePayload("image/png", png().partition(",")[2], 640, 900, source_ref=path)
            return ToolResult(output=f"Loaded image {path}", images=(image,))

    llm, tools = PickyLLM(steps=2), Eyes()
    context = SimpleNamespace(n_input_tokens=0, n_output_tokens=0, n_cache_tokens=0, metadata={})
    agent = VNPTAgent(logs_dir=tmp_path, llm_client=llm, bootstrapper=tools, shell_tool=tools, vision_tool=tools, verifier=tools)
    if finished:
        await agent.run("Xem ảnh", mock_env, context)
        assert images_in(llm.calls[1][1]) == 3
    else:
        with pytest.raises(openai.BadRequestError):
            await agent.run("Xem ảnh", mock_env, context)
    assert '"image_limit"' in (tmp_path / "trajectory.json").read_text(encoding="utf-8")


async def test_prefetched_documents_reach_the_first_prompt(tmp_path, mock_env):
    documents = "=== TÀI LIỆU ĐÃ ĐỌC SẴN ===\nnội dung quy chế"

    class Reader(ScriptedTools):
        async def inspect(self, env):
            info = await super().inspect(env)
            return SimpleNamespace(**vars(info), documents=documents)

    llm = ScriptedLLM(steps=1)
    tools = Reader()
    agent = VNPTAgent(logs_dir=tmp_path, llm_client=llm, bootstrapper=tools, shell_tool=tools, verifier=tools)
    context = SimpleNamespace(n_input_tokens=0, n_output_tokens=0, n_cache_tokens=0, metadata={})
    await agent.run("Đọc quy chế", mock_env, context)
    assert llm.calls[0][1][1]["content"].endswith(documents)


async def test_reduce_images_is_monotonic_against_bad_request_loops():
    compactor = FactCompactor(keep_recent_images=3)
    messages = await play(compactor, [batch(6, 50, images=True)])
    assert images_in(messages) == 6
    assert compactor.reduce_images() is True
    # Even if self._sent was NOT compacted yet (still showing 6 images), second call MUST return False.
    assert images_in(compactor._sent) == 6
    assert compactor.reduce_images() is False

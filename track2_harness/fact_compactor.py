from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import posixpath
import re
from collections.abc import Awaitable, Callable
from typing import Any

from track2_harness.compactor import (
    _SUMMARY_BLOCK_RE,
    _clone_message,
    _extract_combined_text,
    _extract_previous_summary,
    _group_turns,
    _merge_summary_into_user_prompt,
)
from track2_harness.page_reader import Page, PageReader, View, trim
from track2_harness.pinned_facts import SEND_LINE_RE, WEB_RE, PinnedFacts, codes_in, short_names, text_of
from track2_harness.protocols import truncate_head_tail
from track2_harness.tools.results import RESULTS_START, result_paths, split_results
from track2_harness.tools.shell import SAVE_COMMAND_CHARS, SHORTENED_MARK, command_path, method_of
from track2_harness.tools.webdoc import message_lines, name_page

SUMMARY_SYSTEM_PROMPT = """Bạn viết biên bản bàn giao để một kỹ sư AI khác làm tiếp nhiệm vụ đang dở. Chỉ dùng điều có trong lịch sử, không suy đoán. Điều chưa đọc được hoặc chưa rõ thì ghi "chưa rõ"; không tự ghép mã này với mã kia.
Viết tiếng Việt, tối đa khoảng 400 từ, đúng 4 mục, theo thứ tự này:
ĐÃ XONG: việc đã làm và kết quả.
CÒN LẠI: các bước tiếp theo, theo thứ tự; không viết sẵn đáp án hay nội dung file kết quả.
ĐÃ XÁC MINH: quy tắc, số liệu, kết luận; mỗi ý kèm tên file hoặc mã nguồn (ví dụ: a_01.pdf = giấy phép, hết hạn 12/05/2025).
LỖI/ĐÃ THỬ: cách làm thất bại và lý do, để không lặp lại.
Chép nguyên văn mã, tên file, đường dẫn, URL, số. File nào đã biết loại tài liệu thì ghi cả hai (tên file = loại), không dùng cái này thay cái kia. Không tự đặt URL.
Khối PINNED FACTS đã được giữ riêng: không chép lại và không viết điều trái với nó."""

MIN_TURNS_BETWEEN_SUMMARIES = 4
PLANNED_TURNS_LEFT = 25
MAX_KEPT_TURNS = 8
MAX_UNSEEN_IMAGE_TOKENS = 20_000
MAX_UNSEEN_TEXT_CHARS = 40_000
KEEP_COMMAND_TURNS = 3
KEEP_OUTPUT_TURNS = 4
KEEP_IMAGE_TURNS = 2
MAX_DOWNLOADS = 40
MAX_OLD_TALK_CHARS = 1_500
MAX_OLD_SENDS = 8
MAX_OLD_SEND_CHARS = 260
MAX_OLD_ANSWER_CHARS = 500
OLD_COMMAND_HEAD_CHARS = 350
OLD_COMMAND_TAIL_CHARS = 120
TRIM_ABOVE_TOKENS = 9_000

_IMAGE_TOKEN_ESTIMATE = 1_500
_IMAGE_OMITTED = "[earlier screenshot omitted to save context budget]"
_IMAGE_NOT_SHOWN = "[CHƯA HIỂN THỊ: quá nhiều ảnh trong một lượt, hãy gọi lại inspect_image cho ảnh này với enhance khác (none hoặc auto)]"
_IMAGE_REMINDER = (
    "[Ảnh sẽ bị gỡ khỏi hội thoại ở lượt sau, chỉ còn chữ bạn viết ra. Trong câu trả lời này hãy chép dữ liệu thật của "
    "từng ảnh theo mẫu `tên_file#trang: ...`, đủ từng dòng bảng (mã, tên người, ngày, số, dấu ✓/✗) và từng điều kiện "
    "cần dùng; đừng tả chung kiểu 'danh sách 5 phiếu'. Rồi gọi công cụ tiếp theo.]"
)
_IMAGE_COPIED = "[ảnh đã gỡ, nội dung có bằng chữ ở tin nhắn đầu tiên]"
_COPY_NOTE = (
    "[Nội dung các ảnh này đã có bằng chữ ở tin nhắn đầu tiên (BẢN CHÉP ẢNH hoặc TÀI LIỆU ĐÃ ĐỌC SẴN); lượt sau ảnh bị gỡ, bản chữ vẫn còn. "
    "Soát nhanh ảnh với bản chép rồi làm bước tiếp theo, không cần chép lại hay mở lại. Còn trang quyết định nào cần soát thì "
    "mở hết trong một lượt, đừng soát từng trang."
)
_GIVEN_PDF_RE = re.compile(r"^--- (/.+\.pdf) \((\d+) trang\) ---$", re.MULTILINE | re.IGNORECASE)
_PAGE_LABEL = "[Image from inspect_image: "
_PICTURE_NAME = r"[^\s/\\\"'`=?&|;<>()\[\]{},:*$]+\.(?:pdf|png|jpe?g|webp|bmp|gif|tiff?)\b"
_DOWNLOAD_RE = re.compile(_PICTURE_NAME, re.IGNORECASE)
_SAVES_RE = re.compile(r"\s-[a-zA-Z]*[oO]\b|--output|--remote-name|\bwget\b|urlretrieve|\bwb\b|write_bytes|>\s*[\"']?/tmp/")
_SAVED_RESULT_RE = re.compile(rf"(?:\s-o|--output|>)[\s=]*[\"']?(/app/output/(?:[\w.-]+/)*{_PICTURE_NAME})", re.IGNORECASE)
_COPIED_LINE_RE = re.compile(r"^\[Hệ thống đã chép chữ trong (.*?) vào khối .*\]$", re.MULTILINE)
_FACTS_BLOCK_RE = re.compile(r"\n*\[PINNED FACTS\]\n.*?\n\[/PINNED FACTS\]", re.DOTALL)
_PAGES_BLOCK_RE = re.compile(r"\n*\[BẢN CHÉP ẢNH\]\n.*?\n\[/BẢN CHÉP ẢNH\]", re.DOTALL)
_WHOLE_VIEW_RE = re.compile(r"Loaded image (.+?)(?:#page=(\d+))? \(orig=.*?, crop=None, rot=(\d+),")
_FULL_SIZE_RE = re.compile(r"Loaded image (\S.*?) \(orig=(\d+)x(\d+), .*?, crop=None, rot=\d+,[^\n]*\Z")
_LOADED_IMAGE_RE = re.compile(r"(Loaded image [^\n]+?) \(orig=[^\n]*")
_RAN_RE = re.compile(r"(?:\[omitted earlier tool output: \d+ chars \| head: )?\[exit_code=")
_ANSWER_BLOCK_RE = re.compile(r"```(?:json)?\s*[\[{].*?(?:```|\Z)", re.DOTALL)
_KEPT_TALKING_RE = re.compile(r"\|\s*calls=|^(?:assistant|tool): |^--- Turn \d+", re.MULTILINE)
_LINK_RE = re.compile(r"[^,)]*(?:[=→↔⇒:(]|->|\b(?:ứng|khớp|ghép|gắn|thuộc|liên quan|là|của|cho|theo|với)\b)[^,)]*", re.IGNORECASE)
_VALUE_RE = re.compile(r"\w{3,}|\d+")
_CELL_LABEL_RE = re.compile(r"^\d+: (?:[A-Z]{1,3}(?:\(\d+\))?=)?|(?<=\| )[A-Z]{1,3}(?:\(\d+\))?=")
_IN_FILE_NAME_RE = re.compile(r"/|\.(?:pdf|png|jpe?g|webp|xlsx?|csv|docx?|json|txt|xml)\b", re.IGNORECASE)
_RANGE_RE = re.compile(r"(.+\d)[-/](\D.*\d)")
_CLAIM_RE = re.compile(r"(?<![\w/.:-])(?:https?:/)?/[\w.-]+(?:/[\w.-]+)*|(?<![\w/.-])[\w-]+\.(?:pdf|png|jpe?g|xlsx?|csv|docx?|json)\b")


def _unseen_from(messages: list[dict[str, Any]]) -> int:
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].get("role") == "assistant":
            return index + 1
    return len(messages)


def _turn_start(messages: list[dict[str, Any]], turns_back: int) -> int:
    replies = [index for index, message in enumerate(messages) if message.get("role") == "assistant"]
    return replies[-turns_back] if len(replies) >= turns_back else 0


def _new_pictures(messages: list[dict[str, Any]]) -> dict[Page, View]:
    unseen = messages[_unseen_from(messages) :]
    loaded = [text_of(m.get("content")) for m in unseen if m.get("role") == "tool"]
    whole: dict[str, tuple[Page, str]] = {}
    for match in filter(None, map(_WHOLE_VIEW_RE.match, loaded)):
        page = Page(match[1], int(match[2] or 1))
        whole[_page_label(page)] = (page, match[3])
    cropped = {f"{_PAGE_LABEL}{text[13:].partition(' (orig=')[0]}]" for text in loaded if not _WHOLE_VIEW_RE.match(text)}
    pictures: dict[Page, View] = {}
    for message in unseen:
        parts = message.get("content")
        for label, part in zip(parts, parts[1:]) if isinstance(parts, list) else ():
            page, rotation = whole.get(_part_text(label), (None, ""))
            if page and _part_text(label) not in cropped and part.get("type") == "image_url":
                pictures[page] = View(part["image_url"]["url"], rotation)
    return pictures


def _new_downloads(messages: list[dict[str, Any]]) -> list[str]:
    unseen = _unseen_from(messages)
    results = {m.get("tool_call_id"): text_of(m.get("content")) for m in messages[unseen:] if m.get("role") == "tool"}
    known = result_paths("\n".join(text_of(m.get("content")) for m in messages[:unseen]))
    names: dict[str, None] = {}
    for call in messages[unseen - 1].get("tool_calls") or []:
        command, output = str(_arguments_of(call)[1].get("command", "")), results.get(call.get("id"), "")
        if WEB_RE.search(command) and _SAVES_RE.search(command) and output.startswith("[exit_code=0"):
            body, listed = split_results(output)
            new = {name: path for name, path in result_paths(listed).items() if name not in known}
            found = [new.get(name, name) for name in _DOWNLOAD_RE.findall(f"{command}\n{body}") if name in new or "/tmp" in command]
            names.update(dict.fromkeys([*_SAVED_RESULT_RE.findall(command), *found]))
    return list(names)[:MAX_DOWNLOADS]


def _page_label(page: Page) -> str:
    return f"{_PAGE_LABEL}{page.ref}]"


async def _cut_margins(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cut: dict[str, tuple[str, str]] = {}
    sizes = {match[1]: (int(match[2]), int(match[3])) for match in map(_FULL_SIZE_RE.match, map(text_of, (m.get("content") for m in messages))) if match}
    for page, view in _new_pictures(messages).items():
        with contextlib.suppress(Exception):
            picture = await asyncio.to_thread(trim, view.url)
            if picture and picture.kept and page.ref in sizes:
                area = [round(share * side) for share, side in zip(picture.kept, sizes[page.ref] * 2)]
                cut[page.ref] = picture.url, f" [đã cắt lề trắng, ảnh còn lại là vùng {area} của trang]"
    if not cut:
        return messages
    labels = {f"{_PAGE_LABEL}{ref}]": url for ref, (url, _) in cut.items()}
    out = messages[: _unseen_from(messages)]
    for message in messages[len(out) :]:
        message = _clone_message(message)
        content = message.get("content")
        match = _FULL_SIZE_RE.match(text_of(content))
        if message.get("role") == "tool" and match and match[1] in cut:
            message["content"] = text_of(content) + cut[match[1]][1]
        elif isinstance(content, list):
            for label, part in zip(content, content[1:]):
                if _part_text(label) in labels and part.get("type") == "image_url":
                    part["image_url"] = {**part["image_url"], "url": labels[_part_text(label)]}
        out.append(message)
    return out


def _tombstone(text: str, *, with_codes: bool, is_change: bool = False) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    head = lines[0].partition(" [STOP: ")[0][:120] if lines else ""
    if head.startswith("[exit_code=") and len(lines) > 1:
        page = name_page(text) if with_codes else ""
        sends = [line[0][:MAX_OLD_SEND_CHARS] for line in SEND_LINE_RE.finditer(text)]
        if with_codes and (sends or is_change):
            answer, mark, reply = "\n".join(lines[1:]).partition("<title>")
            answer = " / ".join(filter(None, [*answer.splitlines()[-4:], page, *message_lines(reply)[:4]])) if mark else answer
            more = [f"… (+{len(sends) - MAX_OLD_SENDS} lần gửi)"] * (len(sends) > MAX_OLD_SENDS)
            kept = [*sends[:MAX_OLD_SENDS], *more] or [truncate_head_tail(answer, MAX_OLD_ANSWER_CHARS)]
            return "\n".join([f"[omitted earlier tool output: {len(text)} chars | head: {head}", *kept, "]"])
        head += f" {page}" if page and not page.startswith("form ") else f" {lines[1][:140]}{page and f'; {page}'}"
    codes = codes_in(text)[:10] if with_codes and not head.startswith("# Skill") else []
    note = f" | codes: {', '.join(codes)}" if codes else ""
    return f"[omitted earlier tool output: {len(text)} chars | head: {head}{note}]"


def mask_old_observations(
    messages: list[dict[str, Any]],
    *,
    keep_recent: int = 4,
    max_old_chars: int = 1_500,
    with_codes: bool = False,
) -> list[dict[str, Any]]:
    cloned = [_clone_message(m) for m in messages]
    tool_indices = [i for i, m in enumerate(cloned) if m.get("role") == "tool"]
    texts = [i for i in tool_indices if not text_of(cloned[i].get("content")).startswith("Loaded image ")]
    recent_from = _turn_start(cloned, KEEP_OUTPUT_TURNS)
    protected = {i for i in texts[-keep_recent:] if i > recent_from} if keep_recent > 0 else set()
    unseen_from = _unseen_from(cloned)
    commands = {
        str(call.get("id")): str(_arguments_of(call)[1].get("command", "")) for m in messages if with_codes for call in m.get("tool_calls") or []
    }

    for idx in tool_indices:
        if idx in protected or idx >= unseen_from:
            continue
        content = cloned[idx].get("content")
        if not isinstance(content, (str, list)):
            continue
        text = _extract_combined_text(content) if isinstance(content, list) else content
        if text.startswith("Loaded image "):
            cloned[idx]["content"] = _LOADED_IMAGE_RE.sub(r"\1", text)
        elif len(text) > max_old_chars and not text.startswith("[omitted earlier tool output: "):
            command = commands.get(str(cloned[idx].get("tool_call_id")), "")
            cloned[idx]["content"] = _tombstone(text, with_codes=with_codes, is_change=method_of(command) != "")
    _fit_new_results([m for m in cloned[unseen_from:] if m.get("role") == "tool" and isinstance(m.get("content"), str)])
    return cloned


def _fit_new_results(results: list[dict[str, Any]]) -> None:
    room = MAX_UNSEEN_TEXT_CHARS
    waiting = sorted(results, key=lambda m: len(m["content"]))
    while waiting and len(waiting[0]["content"]) <= room // len(waiting):
        room -= len(waiting.pop(0)["content"])
    for message in waiting:
        message["content"] = truncate_head_tail(message["content"], room // len(waiting))


def prune_old_images(
    messages: list[dict[str, Any]],
    *,
    keep_recent_images: int = 3,
    max_unseen_images: int | None = None,
    keep_page_turns: int | None = None,
    copied: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    keep = max(0, keep_recent_images)
    cloned = [_clone_message(m) for m in messages]
    unseen_from = _unseen_from(cloned)
    image_slots: list[tuple[int, int]] = []
    for mi, msg in enumerate(cloned):
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for pi, part in enumerate(content):
            if isinstance(part, dict) and part.get("type") == "image_url":
                image_slots.append((mi, pi))

    seen_slots = [slot for slot in image_slots if slot[0] < unseen_from]
    room = MAX_UNSEEN_IMAGE_TOKENS
    for number, (mi, pi) in enumerate(image_slots[len(seen_slots) :], 1):
        room -= _image_tokens(cloned[mi]["content"][pi])
        if room < 0 or (max_unseen_images is not None and number > max_unseen_images):
            text = _IMAGE_COPIED if _label_of(cloned[mi]["content"], pi) in copied else _IMAGE_NOT_SHOWN
            cloned[mi]["content"][pi] = {"type": "text", "text": text}

    copied_slots = [slot for slot in seen_slots if _label_of(cloned[slot[0]]["content"], slot[1]) in copied]
    for mi, pi in copied_slots:
        cloned[mi]["content"][pi] = {"type": "text", "text": _IMAGE_COPIED}
    spare = max(0, keep - (len(image_slots) - len(seen_slots)))
    pages_from = _turn_start(cloned, keep_page_turns) if keep_page_turns else 0
    kept_slots = [slot for slot in seen_slots if slot not in copied_slots]
    for number, (mi, pi) in enumerate(kept_slots):
        is_page = _label_of(cloned[mi]["content"], pi).startswith("[Image from inspect_image")
        if number < len(kept_slots) - spare or (is_page and mi < pages_from):
            cloned[mi]["content"][pi] = {"type": "text", "text": _IMAGE_OMITTED}
    for mi in {mi for mi, _ in seen_slots}:
        cloned[mi]["content"] = _merge_omitted_images(cloned[mi]["content"])
    return cloned


def _part_text(part: Any) -> str:
    return str(part.get("text", "")) if isinstance(part, dict) else ""


def _label_of(parts: list[Any], index: int) -> str:
    return _part_text(parts[index - 1]) if index else ""


def _merge_omitted_images(parts: list[Any]) -> list[Any]:
    merged: list[Any] = []
    for part in parts:
        text = _part_text(part)
        if text.startswith((_IMAGE_REMINDER, _COPY_NOTE)):
            continue
        if text in (_IMAGE_OMITTED, _IMAGE_COPIED):
            if merged and _part_text(merged[-1]).startswith("[Image from "):
                merged.pop()
            if merged and _part_text(merged[-1]) == text:
                continue
        merged.append(part)
    return merged


def _remind_to_note_images(
    messages: list[dict[str, Any]], repeated: str = "", copied: frozenset[str] = frozenset(), others: int = 0
) -> None:
    for message in messages[_unseen_from(messages) :]:
        content = message.get("content")
        if message.get("role") != "user" or not isinstance(content, list):
            continue
        texts = [_part_text(part) for part in content]
        labels = {text for text in texts if text.startswith("[Image from inspect_image")}
        if labels and not any(text.startswith((_IMAGE_REMINDER, _COPY_NOTE)) for text in texts):
            more = f" Hệ thống cũng đã chép luôn {others} trang ảnh, scan khác cùng thư mục." if others else ""
            note = f"{_COPY_NOTE}{more}]" if labels <= copied else _IMAGE_REMINDER
            content.append({"type": "text", "text": f"{note}\n{repeated}".rstrip()})


def _tell_about_copies(messages: list[dict[str, Any]], pages: list[Page], unread: str) -> None:
    start = _unseen_from(messages)
    for message in messages[:start]:
        if message.get("role") == "tool" and isinstance(message.get("content"), str):
            message["content"] = _COPIED_LINE_RE.sub(r"[đã chép \1]", message["content"])
    unseen = messages[start:]
    results = [m for m in unseen if m.get("role") == "tool" and isinstance(m.get("content"), str)]
    if pages and results and not any(isinstance(m.get("content"), list) for m in unseen):
        names = short_names((posixpath.basename(path), "") for path in dict.fromkeys(page.path for page in pages))
        note = f"Hệ thống đã chép chữ trong {_clip(', '.join(names), 300)} vào khối BẢN CHÉP ẢNH ở tin nhắn đầu tiên: đọc ở đó, không cần mở lại."
        if unread:
            note += f" Chưa chép: {unread}; cần thì mở 1 trang bất kỳ bằng inspect_image, hệ thống sẽ chép hết."
        results[-1]["content"] += f"\n[{note}]"


def _without_results(message: dict[str, Any]) -> dict[str, Any]:
    text = message.get("content")
    if message.get("role") != "tool" or not isinstance(text, str) or RESULTS_START not in text:
        return message
    return {**message, "content": split_results(text)[0]}


def _is_visible(results: str, messages: list[dict[str, Any]]) -> bool:
    texts = [text_of(message.get("content")) for message in messages]
    texts += [str(_arguments_of(call)[1].get("command", "")) for message in messages for call in message.get("tool_calls") or []]
    title, _, *lines = results.splitlines()[:-1] or [results, ""]
    seen = set(_VALUE_RE.findall("\n".join([title, *texts])))
    shown = [line for line in lines if seen.issuperset(_VALUE_RE.findall(_CELL_LABEL_RE.sub("", line)))]
    return sum(map(len, shown)) >= 0.8 * sum(map(len, lines))


def _shorten_old_talk(messages: list[dict[str, Any]]) -> None:
    for message in messages[2 : _turn_start(messages, KEEP_COMMAND_TURNS)]:
        text = text_of(message.get("content"))
        if message.get("role") == "assistant" and not message.get("tool_calls") and len(text) > 2 * MAX_OLD_TALK_CHARS:
            message["content"] = _clip(text, MAX_OLD_TALK_CHARS)


def _add_hints(messages: list[dict[str, Any]], facts: PinnedFacts) -> None:
    results = [m for m in messages[_unseen_from(messages) :] if m.get("role") == "tool" and isinstance(m.get("content"), str)]
    for message in results:
        if message["content"].startswith("[finish_verify "):
            message["content"] = f"{message['content']}\n{facts.finish_hints(message['content'])}".rstrip()
    for hint in (facts.first_write_hint(), facts.formula_hint(), facts.quiet_hint()) if results else ():
        results[-1]["content"] += f"\n{hint}" if hint else ""


def _arguments_of(call: Any) -> tuple[str, dict[str, Any]]:
    function = call.get("function") if isinstance(call, dict) else None
    try:
        arguments = json.loads(function["arguments"])
        return str(function["name"]), arguments if isinstance(arguments, dict) else {}
    except (KeyError, TypeError, ValueError):
        return "", {}


def _shorten_old_commands(messages: list[dict[str, Any]], *, only_replaced: bool = False) -> list[dict[str, Any]]:
    cloned = [_clone_message(m) for m in messages]
    results = {m.get("tool_call_id"): m for m in cloned if m.get("role") == "tool" and isinstance(m.get("content"), str)}
    replies = [m for m in cloned if m.get("role") == "assistant" and m.get("tool_calls")]
    newer_lines: set[str] = set()
    for age, message in enumerate(reversed(replies)):
        for call in reversed(message["tool_calls"]):
            _, arguments = _arguments_of(call)
            command = str(arguments.get("command", ""))
            answer = results.get(call.get("id"))
            if len(command) < SAVE_COMMAND_CHARS or answer is None or SHORTENED_MARK in command:
                continue
            lines = {line.strip() for line in command.splitlines() if len(line.strip()) > 8}
            replaced = len(lines & newer_lines) >= 0.6 * max(1, len(lines))
            newer_lines |= lines
            if age < (1 if replaced else KEEP_COMMAND_TURNS) or (only_replaced and not replaced):
                continue
            head = command[:OLD_COMMAND_HEAD_CHARS]
            tail = command[-OLD_COMMAND_TAIL_CHARS:]
            head, tail = head.rpartition("\n")[0] or head, tail.partition("\n")[2] or tail
            ran = _RAN_RE.match(answer["content"]) is not None
            state = f"bản đủ: {command_path(command)}" if ran else "lệnh này KHÔNG chạy"
            newer = ", đã có bản mới hơn ở dưới" if replaced else ""
            cut = f"{SHORTENED_MARK} {len(command) - len(head) - len(tail)} ký tự{newer}, {state} …]"
            arguments["command"] = f"{head}\n{cut}\n{tail}"
            call["function"] = {**call["function"], "arguments": json.dumps(arguments, ensure_ascii=False)}
    return cloned


def _fold_image_turns(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    folded: list[dict[str, Any]] = []
    recent_from = _turn_start(messages, KEEP_IMAGE_TURNS)
    index = 0
    while index < len(messages):
        message = messages[index]
        index += 1
        folded.append(message)
        if message.get("role") != "assistant" or index > recent_from:
            continue
        results: list[dict[str, Any]] = []
        while index < len(messages) and messages[index].get("role") == "tool":
            results.append(messages[index])
            index += 1
        loaded = {m.get("tool_call_id") for m in results if text_of(m.get("content")).startswith("Loaded image ")}
        first, *others = [call for call in message.get("tool_calls") or [] if call.get("id") in loaded] or [{}]
        if not others:
            folded += results
            continue
        pages = [_arguments_of(call)[1] for call in others]
        names = short_names(
            (str(page.get("path", "")), f"p{page.get('page') or 1}" if str(page.get("path", "")).lower().endswith(".pdf") else "")
            for page in pages
        )
        hidden = {call["id"] for call in others}
        folded[-1] = {**message, "tool_calls": [call for call in message["tool_calls"] if call.get("id") not in hidden]}
        for result in results:
            if result.get("tool_call_id") == first["id"]:
                text = text_of(result.get("content"))
                result = {**result, "content": f"{text} [ẩn bớt {len(others)} lệnh inspect_image khác của lượt này: {', '.join(names)}]"}
            if result.get("tool_call_id") not in hidden:
                folded.append(result)
    return folded


def _image_tokens(part: dict[str, Any]) -> int:
    source = part.get("image_url")
    url = str(source.get("url", "")) if isinstance(source, dict) else ""
    try:
        header = base64.b64decode(url.partition(",")[2][:4_096], validate=True)
    except (binascii.Error, ValueError):
        return _IMAGE_TOKEN_ESTIMATE
    width, height = _image_size(header)
    return min(max(width * height // 1_024, 64), 4_000) if width and height else _IMAGE_TOKEN_ESTIMATE


def _image_size(header: bytes) -> tuple[int, int]:
    if header[:4] == b"\x89PNG" and len(header) >= 24:
        return int.from_bytes(header[16:20], "big"), int.from_bytes(header[20:24], "big")
    at = 2 if header[:2] == b"\xff\xd8" else len(header)
    while at + 9 <= len(header) and header[at] == 0xFF:
        if header[at + 1] in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(header[at + 7 : at + 9], "big"), int.from_bytes(header[at + 5 : at + 7], "big")
        at += 2 + int.from_bytes(header[at + 2 : at + 4], "big")
    return 0, 0


def _estimate_single_message_tokens(msg: dict[str, Any]) -> int:
    image_tokens = 0
    char_count = len(str(msg.get("role", "")))

    name = msg.get("name")
    if name:
        char_count += len(str(name))

    content = msg.get("content")
    if isinstance(content, str):
        char_count += len(content)
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, str):
                char_count += len(part)
            elif isinstance(part, dict):
                ptype = part.get("type")
                if ptype == "image_url":
                    image_tokens += _image_tokens(part)
                elif ptype == "text":
                    char_count += len(str(part.get("text", "")))
                else:
                    char_count += len(json.dumps(part, ensure_ascii=False))
    elif content is not None:
        char_count += len(json.dumps(content, ensure_ascii=False))

    tool_calls = msg.get("tool_calls")
    if tool_calls:
        char_count += len(json.dumps(tool_calls, ensure_ascii=False))

    return image_tokens + int(char_count / 2.5)


def estimate_messages_tokens(
    messages: list[dict[str, Any]],
    *,
    last_prompt_tokens: int = 0,
    last_msg_count: int = 0,
) -> int:
    if last_prompt_tokens > 0 and 0 < last_msg_count <= len(messages):
        delta = sum(_estimate_single_message_tokens(m) for m in messages[last_msg_count:])
        return last_prompt_tokens + delta
    return sum(_estimate_single_message_tokens(m) for m in messages)


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return f"{text[: limit * 2 // 3]} [...] {text[-(limit // 3) :]}"


def _render_turns_for_summary(
    turns: list[list[dict[str, Any]]],
    max_chars: int = 32_000,
    originals: dict[str, str] | None = None,
) -> str:
    originals = originals or {}
    for output_chars, call_chars in ((4_000, 900), (2_600, 700), (1_800, 700), (1_000, 400), (600, 160)):
        rendered = _render_turns(turns, originals, output_chars, call_chars)
        if len(rendered) <= max_chars:
            return rendered
    marker = "\n...[middle turns truncated to preserve newest old turns]...\n"
    budget = max(0, max_chars - len(marker))
    head_len = budget // 4
    tail_len = budget - head_len
    if tail_len <= 0:
        return rendered[-max_chars:]
    return rendered[:head_len] + marker + rendered[-tail_len:]


def _render_turns(
    turns: list[list[dict[str, Any]]],
    originals: dict[str, str],
    output_chars: int,
    call_chars: int,
) -> str:
    lines: list[str] = []
    skills = {str(call.get("id")) for turn in turns for msg in turn for call in msg.get("tool_calls") or [] if _arguments_of(call)[0] == "load_skill"}
    seen: dict[str, int] = {}
    for t_idx, turn in enumerate(turns, start=1):
        lines.append(f"--- Turn {t_idx} ---")
        for msg in turn:
            role = msg.get("role", "unknown")
            content = msg.get("content")
            if isinstance(content, list):
                text = _extract_combined_text(content)
                img_n = sum(
                    1 for p in content if isinstance(p, dict) and p.get("type") == "image_url"
                )
                if img_n:
                    text = f"{text} [+{img_n} image(s)]".strip()
            else:
                text = str(content or "")
            if role == "assistant" and msg.get("tool_calls"):
                calls = [
                    f"{tc.get('function', {}).get('name', '?')}"
                    f"({_clip(str(tc.get('function', {}).get('arguments', '')), call_chars)})"
                    for tc in msg["tool_calls"]
                    if isinstance(tc, dict)
                ]
                lines.append(f"assistant: {_clip(text, output_chars)} | calls={'; '.join(calls)}")
            elif role == "tool":
                text = text if text.startswith("Loaded image ") else originals.get(str(msg.get("tool_call_id")), text)
                title, _, body = text.partition("\n")
                if str(msg.get("tool_call_id")) in skills:
                    text = title
                elif body in seen:
                    text = f"{title}\n[giống hệt kết quả ở Turn {seen[body]}]"
                elif len(body) > 300:
                    seen[body] = t_idx
                lines.append(f"tool: {_clip(text, output_chars)}")
            else:
                lines.append(f"{role}: {text[:600]}")
    return "\n".join(lines)


def _merge_facts_into_user_prompt(user_msg: dict[str, Any], facts: str) -> dict[str, Any]:
    block = facts and (
        "\n\n[PINNED FACTS]\nDo code ghi từ lệnh và kết quả thật. Bản tóm tắt do AI viết, có thể sai: "
        "khi trái với khối này hoặc với tài liệu gốc thì bỏ ý của bản tóm tắt.\n"
        f"{facts}\n[/PINNED FACTS]"
    )
    return _merge_block_into_user_prompt(user_msg, block, _FACTS_BLOCK_RE, (_SUMMARY_BLOCK_RE,))


def _merge_block_into_user_prompt(
    user_msg: dict[str, Any], block: str, pattern: re.Pattern[str], later: tuple[re.Pattern[str], ...]
) -> dict[str, Any]:
    def _place(text: str) -> str:
        if pattern.search(text):
            return pattern.sub(lambda _: block, text, count=1)
        cut = min((match.start() for match in (other.search(text) for other in later) if match), default=len(text))
        return text[:cut].rstrip() + block + text[cut:]

    content = user_msg.get("content")
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                part["text"] = _place(str(part.get("text", "")))
                break
        else:
            content.append({"type": "text", "text": block.strip()})
    else:
        user_msg["content"] = _place(str(content or ""))
    return user_msg


def _codes_seen(text: str) -> set[str]:
    return {*codes_in(text), *codes_in(_IN_FILE_NAME_RE.sub(" ", text))}


def _unknown_claims(summary: str, history: str) -> list[str]:
    def _is_known(claim: str) -> bool:
        folder, _, name = claim.rpartition("/")
        ends = _RANGE_RE.fullmatch(claim)
        return (
            claim in history
            or ("." in name and f"{folder}/" in history and name in history)
            or (ends is not None and all(end in history for end in ends.groups()))
            or not claim.startswith(("/", "http")) and claim.split("/")[0] in history
        )

    claims = dict.fromkeys(claim.rstrip("./") for claim in (*_CLAIM_RE.findall(summary), *codes_in(summary)))
    return [claim for claim in claims if len(claim) >= 5 and not _is_known(claim)]


def _drop_invented_links(summary: str, known: list[set[str]]) -> tuple[str, list[str]]:
    invented: list[str] = []

    def _check(clause: re.Match[str]) -> str:
        codes = codes_in(clause[0])
        links = []
        for first, second in zip(codes, codes[1:]):
            between = clause[0].partition(first)[2].partition(second)[0]
            same_shape = re.sub(r"\d+", "#", first) == re.sub(r"\d+", "#", second)
            if not same_shape and _LINK_RE.fullmatch(between) and not any(seen.issuperset((first, second)) for seen in known):
                links.append(f"{first} với {second}")
        invented.extend(links)
        return f"[đã bỏ một ý: chưa có tài liệu hay kết quả nào ghép {', '.join(links)}]" if links else clause[0]

    return re.sub(r"[^\W_](?:[^\n;.]|\.(?!\s))*", _check, summary), invented


class FactCompactor:
    def __init__(
        self,
        *,
        keep_recent_tools: int = 3,
        max_old_chars: int = 900,
        keep_recent_images: int = 3,
        summarize_threshold_tokens: int = 24_000,
        min_threshold_tokens: int = 16_000,
        token_budget: int = 700_000,
        enable_pinned_facts: bool = True,
    ) -> None:
        self.keep_recent_tools = keep_recent_tools
        self.max_old_chars = max_old_chars
        self.keep_recent_images = keep_recent_images
        self.summarize_threshold_tokens = summarize_threshold_tokens
        self.min_threshold_tokens = min(min_threshold_tokens, summarize_threshold_tokens)
        self.token_budget = token_budget
        self.enable_pinned_facts = bool(enable_pinned_facts)
        self.llm_summary_count = 0
        self._reader: PageReader | None = None
        self._pages_block = ""
        self._max_unseen_images: int | None = None
        self._reset([])

    def _reset(self, messages: list[dict[str, Any]]) -> None:
        task = text_of(messages[1].get("content")) if len(messages) > 1 else ""
        self._facts = PinnedFacts(task)
        self._given = frozenset(Page(path, number) for path, pages in _GIVEN_PDF_RE.findall(task) for number in range(1, int(pages) + 1))
        self._originals: dict[str, str] = {}
        self._history: list[str] = []
        self._codes: list[set[str]] = []
        self._events: list[tuple[str, dict[str, Any]]] = []
        self._sent: list[dict[str, Any]] = []
        self._sent_tokens = 0
        self._spent = 0
        self._scale = 1.0
        self._turns_since_summary = MIN_TURNS_BETWEEN_SUMMARIES
        self._summary_failed = False
        self._show_facts = False
        self._results = ""
        self._results_call = ""

    def read_pages_with(self, reader: PageReader) -> None:
        self._reader = reader

    async def _read_new_pages(self, messages: list[dict[str, Any]], downloaded: list[str]) -> tuple[list[dict[str, Any]], list[Page]]:
        if self._reader is None or len(messages) < 2:
            return messages, []
        messages = await _cut_margins(messages)
        shown = {page: view for page, view in _new_pictures(messages).items() if page not in self._given}
        tried = self._facts.tried
        if not (shown or downloaded or tried):
            return messages, []
        tokens = self._reader.tokens
        try:
            fresh = await self._reader.read(shown, downloaded, tried)
        except Exception as exc:
            self._events.append((f"Page reader failed: {type(exc).__name__}", {"event": "page_reader_failed"}))
            return messages, []
        if not fresh:
            return messages, []
        texts = {page: self._reader.texts[page] for page in fresh}
        self._spent += self._reader.tokens - tokens
        self._history += texts.values()
        for path in {page.path for page in fresh}:
            self._codes.append(set().union(*(_codes_seen(f"{path}\n{text}") for page, text in texts.items() if page.path == path)))
        if self.enable_pinned_facts:
            self._facts.add_pages(self._reader.texts)
        self._pages_block = f"\n\n[BẢN CHÉP ẢNH]\n{self._reader.render()}\n[/BẢN CHÉP ẢNH]"
        self._events.append(
            (
                "[BẢN CHÉP ẢNH]\n" + "\n\n".join(f"=== {page.ref} ===\n{text}" for page, text in texts.items()),
                {"event": "pages_copied", "pages": len(fresh), "opened_by_model": len(shown), "image_tokens": self._reader.tokens - tokens},
            )
        )
        later = (_FACTS_BLOCK_RE, _SUMMARY_BLOCK_RE)
        task = _merge_block_into_user_prompt(_clone_message(messages[1]), self._pages_block, _PAGES_BLOCK_RE, later)
        return [messages[0], task, *messages[2:]], [page for page in fresh if page not in shown]

    def _copied(self) -> frozenset[str]:
        return frozenset(map(_page_label, [*self._given, *self._reader.texts])) if self._reader else frozenset()

    def _observe(self, messages: list[dict[str, Any]]) -> None:
        known = len(self._sent)
        if not known or len(messages) < known or any(a is not b for a, b in zip(messages, self._sent)):
            self._reset(messages)
            known = 0
        for message in messages[known:]:
            text = text_of(message.get("content"))
            self._history.append(text)
            if message.get("role") == "tool":
                text, results = split_results(text)
                if results:
                    self._results, self._results_call = results, str(message.get("tool_call_id"))
                    self._facts.see_results()
                    message = {**message, "content": text}
                self._originals[str(message.get("tool_call_id"))] = text
            elif message.get("role") == "assistant":
                self._turns_since_summary += 1
                text += json.dumps(message.get("tool_calls") or [], ensure_ascii=False)
                self._history[-1] = text
            if message.get("role") == "assistant" or not self._codes:
                self._codes.append(set())
            self._codes[-1].update(_codes_seen(text))
            if self.enable_pinned_facts:
                self._facts.observe(message)

    def _limit(self) -> int:
        fair_share = (self.token_budget - self._spent) // PLANNED_TURNS_LEFT
        return min(self.summarize_threshold_tokens, max(self.min_threshold_tokens, fair_share))

    def _tokens(self, messages: list[dict[str, Any]]) -> int:
        return int(estimate_messages_tokens(messages) * self._scale)

    def _place_results(self, messages: list[dict[str, Any]]) -> str:
        written = [n for n, m in enumerate(messages) if m.get("role") == "tool" and str(m.get("tool_call_id")) == self._results_call]
        if not self._results or not written:
            return self._results
        asked = _unseen_from(messages[: written[-1]]) - 1
        shown = self._results.partition("\n")[0] if _is_visible(self._results, messages[asked:]) else self._results
        message = messages[written[-1]]
        messages[written[-1]] = {**message, "content": f"{text_of(message.get('content'))}\n{shown}"}
        return ""

    def _deliver(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        facts = "\n".join(filter(None, (self._facts.render() if self._show_facts else "", self._place_results(messages))))
        if len(messages) > 1 and messages[1].get("role") == "user" and (facts or _FACTS_BLOCK_RE.search(text_of(messages[1].get("content")))):
            messages[1] = _merge_facts_into_user_prompt(_clone_message(messages[1]), facts)
        self._sent = list(messages)
        self._sent_tokens = estimate_messages_tokens(messages)
        return messages

    def reduce_images(self) -> bool:
        if self._max_unseen_images is not None and self._max_unseen_images <= self.keep_recent_images:
            return False
        parts = [part for message in self._sent if isinstance(message.get("content"), list) for part in message["content"]]
        shown = sum(isinstance(part, dict) and part.get("type") == "image_url" for part in parts)
        if shown <= self.keep_recent_images:
            return False
        self._max_unseen_images = self.keep_recent_images
        self._events.append(
            (f"Request with {shown} images was refused, new limit {self._max_unseen_images}", {"event": "image_limit"})
        )
        return True

    def take_events(self) -> list[tuple[str, dict[str, Any]]]:
        events, self._events = self._events, []
        return events

    def _mask(self, messages: list[dict[str, Any]], keep_recent: int, max_old_chars: int, images: int) -> list[dict[str, Any]]:
        out = mask_old_observations(
            messages,
            keep_recent=keep_recent,
            max_old_chars=max_old_chars,
            with_codes=self.enable_pinned_facts,
        )
        return prune_old_images(
            out,
            keep_recent_images=images,
            max_unseen_images=self._max_unseen_images,
            keep_page_turns=KEEP_IMAGE_TURNS,
            copied=self._copied(),
        )

    def compact_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return self._mask(messages, self.keep_recent_tools, self.max_old_chars, self.keep_recent_images)

    async def compact_with_llm(
        self,
        messages: list[dict[str, Any]],
        *,
        summarizer: Callable[[str], Awaitable[str]] | None = None,
        last_prompt_tokens: int = 0,
        **_unused: Any,
    ) -> list[dict[str, Any]]:
        self._observe(messages)
        if last_prompt_tokens > 0 and self._sent_tokens > 0:
            self._scale = min(1.5, max(0.6, last_prompt_tokens / self._sent_tokens))
        self._spent += max(0, last_prompt_tokens)
        messages, others = await self._read_new_pages([*map(_without_results, messages)], _new_downloads(messages))
        fixed = int(len(self._pages_block) / 2.5 * self._scale)
        limit = self._limit() + fixed
        trim_above = TRIM_ABOVE_TOKENS + fixed
        out = _shorten_old_commands(_fold_image_turns(self.compact_messages(messages)), only_replaced=True)
        _remind_to_note_images(out, self._facts.repeated_views(), self._copied(), len(others))
        _tell_about_copies(out, others, self._facts.unread() if self.enable_pinned_facts else "")
        if self._pages_block:
            _shorten_old_talk(out)
        if self.enable_pinned_facts:
            _add_hints(out, self._facts)
        for goal, squeeze in (
            (trim_above, _shorten_old_commands),
            (trim_above, lambda current: self._mask(current, self.keep_recent_tools, 500, self.keep_recent_images)),
            (limit, lambda current: self._mask(current, 2, 500, 2)),
            (limit, lambda current: self._mask(current, 1, 500, 1)),
        ):
            if self._tokens(out) <= min(goal, limit):
                return self._deliver(out)
            out = squeeze(out)

        tokens_before = self._tokens(out)
        turns = _group_turns(out)
        if tokens_before <= limit or summarizer is None or len(out) <= 2 or len(turns) <= 1:
            return self._deliver(out)
        if self._turns_since_summary < MIN_TURNS_BETWEEN_SUMMARIES and (self._summary_failed or tokens_before < 1.5 * limit):
            return self._deliver(out)

        keep_turns = 1
        while keep_turns < min(MAX_KEPT_TURNS, len(turns) - 1):
            kept = [message for turn in turns[-keep_turns - 1 :] for message in turn]
            if keep_turns >= 2 and self._tokens(kept) > 0.35 * limit:
                break
            keep_turns += 1
        old_turns = turns[:-keep_turns]
        recent_turns = turns[-keep_turns:]
        while len(recent_turns) > 1 and recent_turns[0][0].get("role") != "assistant":
            old_turns.append(recent_turns.pop(0))
        if recent_turns[0][0].get("role") != "assistant":
            return self._deliver(out)

        self._show_facts = self.enable_pinned_facts
        self._turns_since_summary, self._summary_failed = 0, True
        facts = "\n".join(filter(None, (self._facts.render() if self.enable_pinned_facts else "", self._results)))
        try:
            summary = str(await summarizer(self._summary_request(out[1], old_turns, facts)) or "").strip()
        except Exception as exc:
            self._events.append((f"Context compaction failed: {type(exc).__name__}", {"event": "context_compaction_failed"}))
            return self._deliver(out)
        if _KEPT_TALKING_RE.search(summary):
            self._events.append(
                (f"Context compaction refused, the model continued the conversation:\n{summary}", {"event": "context_compaction_failed"})
            )
            return self._deliver(out)
        if not summary:
            return self._deliver(out)
        self._summary_failed = False
        summary = _ANSWER_BLOCK_RE.sub("[đã bỏ đáp án viết sẵn: tự lập lại từ ghi chú và tài liệu gốc]", summary)

        invented: list[str] = []
        if self.enable_pinned_facts:
            summary, invented = _drop_invented_links(summary, self._codes)
        unknown = _unknown_claims(summary, "\n".join(self._history))
        if unknown:
            summary += f"\nCẢNH BÁO: chưa từng thấy trong lịch sử thật, phải kiểm tra trước khi dùng: {', '.join(unknown[:12])}"
        merged_user = _merge_summary_into_user_prompt(_clone_message(out[1]), summary)
        out = self._deliver([_clone_message(out[0]), merged_user, *(message for turn in recent_turns for message in turn)])
        self.llm_summary_count += 1
        self._events.append(
            (
                f"[WORKING SCRATCHPAD]\n{summary}\n[/WORKING SCRATCHPAD]" + (f"\n\n[PINNED FACTS]\n{facts}\n[/PINNED FACTS]" if facts else ""),
                {
                    "event": "context_compaction",
                    "index": self.llm_summary_count,
                    "turns_compacted": len(old_turns),
                    "turns_kept": len(recent_turns),
                    "estimated_tokens_before": tokens_before,
                    "estimated_tokens_after": self._tokens(out),
                    "unknown_claims": unknown,
                    "invented_links": invented,
                },
            )
        )
        return out

    def _summary_request(self, user_msg: dict[str, Any], old_turns: list[list[dict[str, Any]]], facts: str) -> str:
        task = text_of(user_msg.get("content")).partition("=== ẢNH CHỤP MÔI TRƯỜNG")[0]
        for block in (_PAGES_BLOCK_RE, _FACTS_BLOCK_RE, _SUMMARY_BLOCK_RE):
            task = block.sub("", task)
        parts = [_clip(task.strip(), 4_000)]
        if facts:
            parts.append(f"[PINNED FACTS]\n{facts}\n[/PINNED FACTS]")
        if self._pages_block:
            parts.append("Nội dung ảnh, trang scan đã có BẢN CHÉP ẢNH giữ riêng: không chép lại, chỉ ghi kết luận rút ra từ đó.")
        previous = _extract_previous_summary(user_msg)
        if previous:
            parts.append(f"=== PREVIOUS SUMMARY ===\n{previous}")
        parts.append(f"=== NEWER TURNS ===\n{_render_turns_for_summary(old_turns, originals=self._originals)}")
        parts.append(
            "=== HẾT LỊCH SỬ ===\nViết biên bản bàn giao đúng 4 mục, bắt đầu bằng ĐÃ XONG. "
            "Không viết tiếp hội thoại, không gọi công cụ, không quyết định thay."
        )
        return "\n\n".join(parts)

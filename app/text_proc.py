import re
import unicodedata
from bisect import bisect_right
from html.parser import HTMLParser
from pathlib import Path

# Danh sách từ viết tắt
ABBREVIATIONS = (
    "PGS.TS.",
    "ThS.",
    "PGS.",
    "TS.",
    "GS.",
    "TP.",
    "BS.",
    "Mr.",
    "Mrs.",
    "Dr.",
)
SENTENCE_BOUNDARY = re.compile(r'(?P<japanese>[。！？]+[」』）】〕〉》”’]*)\s*|(?<=[.!?])\s+')
JAPANESE_TEXT = re.compile(r"[ぁ-ヿ㐀-鿿]")
CLAUSE_BOUNDARY = re.compile(r"[、，；：]+|\s+")


def normalize_text(text: str) -> str:
    """Chuẩn hóa văn bản tiếng Việt."""

    # Chuẩn hóa Unicode
    text = unicodedata.normalize("NFC", text)

    # Loại bỏ ký tự ẩn
    text = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", text)

    # Chuẩn hóa dấu ba chấm
    text = text.replace("…", "...")

    # Loại bỏ khoảng trắng thừa
    text = re.sub(r"\s+", " ", text)

    # Xóa khoảng trắng trước dấu câu
    text = re.sub(r"\s+([,.!?;:])", r"\1", text)

    return text.strip()


def split_sentences(text: str) -> list[str]:
    """Tách câu tiếng Việt và tiếng Nhật, giữ dấu kết câu."""
    return _split_normalized(normalize_text(text))


def _split_normalized(text: str) -> list[str]:
    if not text:
        return []

    abbreviations = "|".join(
        re.escape(item) for item in ABBREVIATIONS
    )

    protected = re.compile(
        rf"(?<!\w)(?:{abbreviations})|(?<=\d)\.(?=\d)",
        re.IGNORECASE,
    )

    marker = "\ue000"

    while marker in text:
        marker += "\ue000"

    # Bảo vệ dấu chấm trong từ viết tắt và số
    text = protected.sub(
        lambda match: match.group().replace(".", marker),
        text,
    )

    sentences = []
    start = 0
    for match in SENTENCE_BOUNDARY.finditer(text):
        end = match.end("japanese") if match["japanese"] else match.start()
        sentences.append(text[start:end])
        start = match.end()
    sentences.append(text[start:])

    return [
        sentence.replace(marker, ".").strip()
        for sentence in sentences
        if sentence.strip()
    ]


def _japanese_word_ends(sentence: str) -> list[int]:
    try:
        from .japanese import japanese_tagger

        tokens = japanese_tagger()(sentence)
    except (ImportError, RuntimeError):
        # Preview also works on installations without the optional dictionary.
        return []
    ends = []
    offset = 0
    for token in tokens:
        start = sentence.find(token.surface, offset)
        if start < 0:
            break
        offset = start + len(token.surface)
        ends.append(offset)
    return ends


def _chunk_japanese_sentence(sentence: str, limit: int):
    clause_ends = [match.end() for match in CLAUSE_BOUNDARY.finditer(sentence)]
    word_ends = None
    start = 0
    while len(sentence) - start > limit:
        end = start + limit
        i = bisect_right(clause_ends, end) - 1
        if i >= 0 and clause_ends[i] > start:
            end = clause_ends[i]
        else:
            if word_ends is None:
                word_ends = _japanese_word_ends(sentence)
            i = bisect_right(word_ends, end) - 1
            if i >= 0 and word_ends[i] > start:
                end = word_ends[i]
        # Do not strand the final punctuation in a separate, silent TTS job.
        if len(sentence) - end <= limit and not any(c.isalnum() for c in sentence[end:]):
            last = next((i for i in range(end - 1, start, -1) if sentence[i].isalnum()), None)
            if last is not None and len(sentence) - last <= limit:
                end = last
                if word_ends is None:
                    word_ends = _japanese_word_ends(sentence)

                i = bisect_right(word_ends, last) - 1
                if i >= 0:
                    boundary = word_ends[i]
                    if boundary > start and len(sentence) - boundary <= limit:
                        end = boundary
        chunk = sentence[start:end].strip()
        if chunk:
            yield chunk
        start = end
    if tail := sentence[start:].strip():
        yield tail


def chunk_text(
    text: str,
    max_chars: int = 250
) -> list[str]:
    """Chia văn bản dài thành các đoạn nhỏ."""

    if max_chars <= 0:
        raise ValueError("max_chars phải lớn hơn 0")

    chunks = []
    current = ""
    text = normalize_text(text)
    offset = 0

    for sentence in _split_normalized(text):
        position = text.index(sentence, offset)
        gap = text[offset:position]
        offset = position + len(sentence)

        # Nếu câu quá dài, chia theo từng từ
        if len(sentence) > max_chars:

            if current:
                chunks.append(current)
                current = ""

            if JAPANESE_TEXT.search(sentence):
                chunks.extend(_chunk_japanese_sentence(sentence, max_chars))
                continue

            for word in sentence.split():

                # Xử lý từ vượt quá giới hạn
                if len(word) > max_chars:
                    if current:
                        chunks.append(current)
                        current = ""

                    while len(word) > max_chars:
                        chunks.append(word[:max_chars])
                        word = word[max_chars:]

                combined = f"{current} {word}".strip()

                if len(combined) <= max_chars:
                    current = combined
                else:
                    if current:
                        chunks.append(current)

                    current = word

        # Nếu câu không vượt quá giới hạn
        else:
            combined = f"{current}{gap}{sentence}".strip()

            if len(combined) <= max_chars:
                current = combined
            else:
                if current:
                    chunks.append(current)

                current = sentence

    if current:
        chunks.append(current)

    return chunks

def parse_txt(
    file_path: str | Path,
    max_chars: int = 250
) -> list[str]:
    """Đọc và xử lý nội dung file TXT."""

    path = Path(file_path)

    # Kiểm tra định dạng file
    if path.suffix.lower() != ".txt":
        raise ValueError("Chỉ hỗ trợ file .txt")

    # Kiểm tra file có tồn tại không
    if not path.is_file():
        raise FileNotFoundError(f"Không tìm thấy file: {path}")

    # Đọc nội dung file tiếng Việt
    text = path.read_text(encoding="utf-8-sig")

    # Chuẩn hóa và chia văn bản
    return chunk_text(text, max_chars)

def timestamp_to_ms(timestamp: str) -> int:
    """Chuyển thời gian SRT sang mili giây."""

    hours, minutes, rest = timestamp.split(":")
    seconds, milliseconds = rest.split(",")

    return (
        int(hours) * 3600000
        + int(minutes) * 60000
        + int(seconds) * 1000
        + int(milliseconds)
    )
class _SubtitleText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag == "br":
            self.parts.append(" ")


def parse_srt(file_path: str | Path) -> list[dict]:
    """Đọc và xử lý nội dung file phụ đề SRT."""

    path = Path(file_path)

    # Kiểm tra định dạng file
    if path.suffix.lower() != ".srt":
        raise ValueError("Chỉ hỗ trợ file .srt")

    # Kiểm tra file tồn tại
    if not path.is_file():
        raise FileNotFoundError(
            f"Không tìm thấy file: {path}"
        )

    return parse_srt_text(path.read_text(encoding="utf-8-sig"))


def parse_srt_text(content: str) -> list[dict]:
    content = content.replace("\r\n", "\n").replace("\r", "\n")

    # Xử lý file rỗng
    if not content.strip():
        return []

    # Tách các khối phụ đề
    blocks = re.split(r"\n\s*\n", content.strip())

    subtitles = []

    # Định dạng thời gian SRT
    time_pattern = (
        r"(\d{2}:[0-5]\d:[0-5]\d,\d{3})"
        r"\s*-->\s*"
        r"(\d{2}:[0-5]\d:[0-5]\d,\d{3})"
    )

    for block in blocks:

        lines = block.strip().splitlines()

        # Kiểm tra cấu trúc phụ đề
        if len(lines) < 3:
            raise ValueError("Khối phụ đề không hợp lệ")

        # Lấy số thứ tự
        index = int(lines[0].strip())

        # Lấy thời gian bắt đầu và kết thúc
        match = re.fullmatch(
            time_pattern,
            lines[1].strip()
        )

        if not match:
            raise ValueError("Thời gian SRT không hợp lệ")

        start, end = match.groups()

        start_ms = timestamp_to_ms(start)
        end_ms = timestamp_to_ms(end)

        # Kiểm tra khoảng thời gian
        if end_ms <= start_ms:
            raise ValueError(
                "Thời gian kết thúc phải lớn hơn bắt đầu"
            )

        # Ghép các dòng nội dung
        text = " ".join(lines[2:])

        parser = _SubtitleText()
        parser.feed(text)
        parser.close()
        text = normalize_text("".join(parser.parts))

        # Lưu kết quả
        if text:
            subtitles.append({
                "index": index,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "text": text,
            })

    return subtitles

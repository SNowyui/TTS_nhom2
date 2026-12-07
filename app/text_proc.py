import re
import unicodedata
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
    """Tách văn bản tiếng Việt thành từng câu."""

    text = normalize_text(text)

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

    # Tách câu
    sentences = re.split(r"(?<=[.!?])\s+", text)

    return [
        sentence.replace(marker, ".").strip()
        for sentence in sentences
        if sentence.strip()
    ]
def chunk_text(
    text: str,
    max_chars: int = 250
) -> list[str]:
    """Chia văn bản dài thành các đoạn nhỏ."""

    if max_chars <= 0:
        raise ValueError("max_chars phải lớn hơn 0")

    chunks = []
    current = ""

    for sentence in split_sentences(text):

        # Nếu câu quá dài, chia theo từng từ
        if len(sentence) > max_chars:

            if current:
                chunks.append(current)
                current = ""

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
            combined = f"{current} {sentence}".strip()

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

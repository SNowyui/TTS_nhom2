import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from app.text_proc import (
    normalize_text,
    split_sentences,
    chunk_text,
    parse_txt,
    timestamp_to_ms,
    parse_srt,
)


class TestTextProc(unittest.TestCase):

    # 1. Kiểm tra chuẩn hóa văn bản
    def test_normalize_text(self):
        self.assertEqual(
            normalize_text("Xin   chào   các bạn !"),
            "Xin chào các bạn!"
        )

    # 2. Kiểm tra Unicode tiếng Việt
    def test_unicode(self):
        self.assertEqual(
            normalize_text("a\u0301"),
            "á"
        )

    # 3. Kiểm tra ký tự ẩn
    def test_hidden_characters(self):
        self.assertEqual(
            normalize_text("Xin\u200b chào"),
            "Xin chào"
        )

    # 4. Kiểm tra tách câu
    def test_split_sentences(self):
        self.assertEqual(
            split_sentences(
                "Xin chào. Bạn khỏe không?"
            ),
            [
                "Xin chào.",
                "Bạn khỏe không?"
            ]
        )

    # 5. Kiểm tra từ viết tắt
    def test_abbreviation(self):
        self.assertEqual(
            split_sentences(
                "Tôi sống ở TP. Hồ Chí Minh."
            ),
            ["Tôi sống ở TP. Hồ Chí Minh."]
        )

    # 6. Kiểm tra số thập phân
    def test_decimal(self):
        self.assertEqual(
            split_sentences(
                "Số pi là 3.14. Đây là số thập phân."
            ),
            [
                "Số pi là 3.14.",
                "Đây là số thập phân."
            ]
        )

    # 7. Kiểm tra chia văn bản dài
    def test_chunk_text(self):
        chunks = chunk_text(
            "Xin chào các bạn. " * 100,
            50
        )

        self.assertTrue(len(chunks) > 1)

        self.assertTrue(
            all(len(chunk) <= 50 for chunk in chunks)
        )

    def test_japanese_sentences_preserve_punctuation_and_quotes(self):
        self.assertEqual(
            split_sentences("今日は晴れです。『本当！？』いいですね！"),
            ["今日は晴れです。", "『本当！？』", "いいですね！"],
        )
        text = "今日はいい天気です。" * 18 + "よろしくお願いします！" * 17
        chunks = chunk_text(text)
        self.assertEqual("".join(chunks), text)
        self.assertTrue(all(len(chunk) <= 250 and chunk[-1] in "。！" for chunk in chunks))

    def test_japanese_long_sentence_uses_clause_and_word_boundaries(self):
        self.assertEqual(chunk_text("来週また連絡します、明日は休みです。", 11),
                         ["来週また連絡します、", "明日は休みです。"])
        self.assertEqual(chunk_text("東京に行きます", 3), ["東京に", "行き", "ます"])

    def test_japanese_chunk_preserves_final_word(self):
        prefix = "東京" * 124
        text = prefix + "大学。"
        self.assertEqual(chunk_text(text), [prefix, "大学。"])

    def test_japanese_terminal_marks_are_not_a_separate_job(self):
        text = "あ" * 250 + "。"
        chunks = chunk_text(text)
        self.assertEqual("".join(chunks), text)
        self.assertTrue(all(len(part) <= 250 and any(c.isalnum() for c in part) for part in chunks))

    # 8. Kiểm tra văn bản rỗng
    def test_empty_text(self):
        self.assertEqual(normalize_text(""), "")
        self.assertEqual(split_sentences(""), [])
        self.assertEqual(chunk_text(""), [])

    # 9. Kiểm tra giới hạn không hợp lệ
    def test_invalid_limit(self):
        with self.assertRaises(ValueError):
            chunk_text("Xin chào", 0)

    # 10. Kiểm tra parser TXT
    def test_parse_txt(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "sample.txt"

            path.write_text(
                "Xin   chào !",
                encoding="utf-8-sig"
            )

            self.assertEqual(
                parse_txt(path),
                ["Xin chào!"]
            )

    # 11. Kiểm tra TXT không tồn tại
    def test_txt_not_found(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "missing.txt"

            with self.assertRaises(FileNotFoundError):
                parse_txt(path)

    # 12. Kiểm tra chuyển đổi thời gian
    def test_timestamp_to_ms(self):
        self.assertEqual(
            timestamp_to_ms("00:00:05,500"),
            5500
        )

    # 13. Kiểm tra parser SRT
    def test_parse_srt(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "sample.srt"

            path.write_text(
                "1\n"
                "00:00:01,000 --> 00:00:04,000\n"
                "<i>Xin   chào !</i>\n",
                encoding="utf-8"
            )

            self.assertEqual(
                parse_srt(path),
                [{
                    "index": 1,
                    "start_ms": 1000,
                    "end_ms": 4000,
                    "text": "Xin chào!"
                }]
            )

    # 14. Kiểm tra SRT sai thời gian
    def test_invalid_srt_duration(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "invalid.srt"

            path.write_text(
                "1\n"
                "00:00:05,000 --> 00:00:02,000\n"
                "Xin chào.\n",
                encoding="utf-8"
            )

            with self.assertRaises(ValueError):
                parse_srt(path)

    # 15. Kiểm tra sai định dạng file
    def test_invalid_extension(self):
        with self.assertRaises(ValueError):
            parse_txt("sample.pdf")

        with self.assertRaises(ValueError):
            parse_srt("sample.txt")


if __name__ == "__main__":
    unittest.main()
    # 16. Kiểm tra dữ liệu SRT cung cấp cho Backend
    def test_srt_backend_data(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "backend.srt"

            path.write_text(
                "1\n"
                "00:00:01,000 --> 00:00:04,000\n"
                "Xin   chào các bạn !\n"
                "\n"
                "2\n"
                "00:00:05,000 --> 00:00:08,000\n"
                "Hôm nay tôi học Python.\n"
                "\n"
                "3\n"
                "00:00:09,000 --> 00:00:12,000\n"
                "Tôi đang thực hiện dự án.\n"
                "VieNeu-TTS.\n",
                encoding="utf-8"
            )

            result = parse_srt(path)

            expected = [
                {
                    "index": 1,
                    "start_ms": 1000,
                    "end_ms": 4000,
                    "text": "Xin chào các bạn!"
                },
                {
                    "index": 2,
                    "start_ms": 5000,
                    "end_ms": 8000,
                    "text": "Hôm nay tôi học Python."
                },
                {
                    "index": 3,
                    "start_ms": 9000,
                    "end_ms": 12000,
                    "text": "Tôi đang thực hiện dự án. VieNeu-TTS."
                }
            ]

            self.assertEqual(result, expected)


if __name__ == "__main__":
    unittest.main()

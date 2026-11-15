# Benchmark Sonify hiện tại với speak_translated_faster.py

Ngày đo: 2026-10-01. 5 lượt cho mỗi mẫu và mỗi engine; 60 phép đo thành công.

Script cũ dùng google_new và new_lang_tool; Sonify dùng translator hiện tại và release binary fast-tts mới, ghép đoạn mặc định. Sonify truyền nguyên text cho TTS.

## Trung vị (giây)

| Mẫu | Dịch cũ | Dịch Sonify | TTS cũ | TTS Sonify |
| --- | ---: | ---: | ---: | ---: |
| Ngắn (28 ký tự) | 0.143 | 0.131 | 0.268 | 0.223 |
| Dài (1.091 ký tự) | 0.152 | 0.181 | 1.221 | 0.531 |
| 20 đoạn ngắn (1.138 ký tự) | 0.176 | 0.137 | 0.738 | 0.700 |

## Khoảng dao động TTS (min–max, giây)

| Mẫu | Script cũ | Sonify |
| --- | ---: | ---: |
| Ngắn (28 ký tự) | 0.220–0.297 | 0.206–1.206 |
| Dài (1.091 ký tự) | 0.566–7.956 | 0.510–1.382 |
| 20 đoạn ngắn (1.138 ký tự) | 0.427–1.167 | 0.457–2.127 |

## Phương pháp và giới hạn

- Xóa cache dịch Sonify trước từng lượt, đảo thứ tự chạy ở lượt chẵn. Không có lượt làm nóng riêng; cache phía dịch vụ không kiểm soát được.
- Dịch theo đường xử lý của script cũ: thay CR/LF bằng dấu cách trước google_new. Sonify giữ xuống dòng. Bản dịch hai bên giống nhau ở mẫu ngắn và dài, khác nhau ở mẫu nhiều đoạn.
- Để so TTS trên cùng nội dung, hai engine nhận cùng bản dịch Sonify đầu tiên thành công; đường cũ bỏ CR/LF. Tính khởi động binary, tải toàn bộ audio và tạo/đọc MP3.
- Chưa đo lấy vùng chọn, CLI startup, IPC daemon, thông báo hay phát âm thanh. Đây là benchmark riêng dịch/TTS, không chạy nguyên script tương tác desktop.
- Mẫu tổng hợp có câu lặp lại; 5 lượt và mạng dao động mạnh. Chưa thể khẳng định mức tăng tốc ổn định trên mọi văn bản.

## Chạy lại

```bash
uv run python tools/benchmark_legacy.py --rounds 5 \
  --legacy-root /data/IMPORTANT/My-utilities \
  --fast-tts-bin /data/IMPORTANT/lab/fast_tts/target/release/fast-tts \
  --output docs/benchmarks/benchmark-results-current.json
```

Dữ liệu từng lượt: [benchmark-results-current.json](benchmark-results-current.json).

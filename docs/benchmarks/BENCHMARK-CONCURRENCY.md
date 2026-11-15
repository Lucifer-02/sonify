# Benchmark concurrency fast-tts

Ngày đo: 2026-10-01. 5 lượt mỗi mẫu/engine, 60 phép đo thành công. Cùng text tiếng Việt, xoay thứ tự engine mỗi lượt. Sonify tắt logging như mặc định mới.

## Trung vị TTS, giây

| Mẫu | Ký tự | Engine cũ | 4 jobs | 8 jobs | 16 jobs |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ngắn | 41 | 0.220 | 0.233 | 0.226 | 0.225 |
| 20 đoạn ngắn | 1178 | 0.620 | 0.645 | 0.357 | 0.386 |
| Bài dài | 4639 | 3.844 | 3.127 | 2.043 | 2.805 |

8 jobs giảm trung vị khoảng 45% với 20 đoạn ngắn và 35% với bài dài so với 4 jobs. Trong lần đo này, 8 jobs cũng nhanh hơn new_lang_tool khoảng 42% và 47% tương ứng. Mẫu ngắn gần như không được lợi vì chỉ có một request.

## Bài dài: min–max, giây

| Engine | Min | Max |
| --- | ---: | ---: |
| legacy | 1.408 | 10.604 |
| fast-tts-4 | 2.639 | 4.744 |
| fast-tts-8 | 1.230 | 5.423 |
| fast-tts-16 | 0.580 | 23.038 |

Chọn mặc định Sonify là 8 jobs. 16 jobs không cải thiện trung vị trong lần đo này và có lượt kéo dài 23 giây; chưa xác định nguyên nhân của lượt chậm. Không kết luận concurrency cao hơn luôn nhanh hơn hoặc luôn ổn định hơn.

## Giới hạn

- Tính thời gian khởi động subprocess và tạo toàn bộ MP3; không tính dịch, selection, CLI startup, IPC hoặc playback.
- Cũ dùng new_lang_tool; mới gọi tts.synthesize thực tế với timeout và kiểm tra output. Cũ bỏ xuống dòng, engine mới tự chuẩn hóa và ghép đoạn.
- Mẫu bài dài có câu lặp; cache phía dịch vụ và dao động mạng không kiểm soát được. Không có lượt làm nóng riêng. Những tỷ lệ trên chỉ mô tả lần đo này.
- Số byte audio thay đổi nhẹ giữa các lượt; số byte không phải phép kiểm tra chất lượng hay tính đầy đủ của lời đọc.

## Chạy lại

```bash
uv run python tools/benchmark_tts_jobs.py --rounds 5 --jobs 4 8 16 \
  --fast-tts-bin ../fast_tts/target/release/fast-tts \
  --output docs/benchmarks/benchmark-results-concurrency.json
```

Dữ liệu: [benchmark-results-concurrency.json](benchmark-results-concurrency.json).

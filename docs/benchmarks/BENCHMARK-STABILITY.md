# Benchmark Sonify sau cải thiện ổn định và debug

Ngày đo: 2026-10-01. 5 lượt/mẫu/engine, 60 phép đo thành công.

Đường cũ: google_new và new_lang_tool từ speak_translated_faster.py. Sonify: translator hiện tại, fast-tts release ghép đoạn mặc định, logging INFO được bật như khi sử dụng CLI. Cache dịch Sonify bị xóa trước từng lượt, thứ tự đảo ở lượt chẵn.

## Trung vị, giây

| Mẫu | Dịch cũ | Dịch Sonify | TTS cũ | TTS Sonify |
| --- | ---: | ---: | ---: | ---: |
| Ngắn (28 ký tự) | 0.133 | 0.136 | 0.244 | 0.280 |
| Dài (1.091 ký tự) | 0.148 | 0.144 | 0.509 | 0.541 |
| 20 đoạn ngắn (1.138 ký tự) | 0.176 | 0.140 | 0.451 | 0.716 |

## Dao động TTS, min–max (giây)

| Mẫu | Cũ | Sonify |
| --- | ---: | ---: |
| Ngắn (28 ký tự) | 0.214–0.318 | 0.189–0.483 |
| Dài (1.091 ký tự) | 0.469–2.446 | 0.492–1.208 |
| 20 đoạn ngắn (1.138 ký tự) | 0.336–0.560 | 0.591–0.806 |

## Nhận xét

- Dịch tương đương trong bộ mẫu này. Hai bản dịch giống nhau ở mẫu ngắn/dài; mẫu nhiều đoạn khác nhau do script cũ bỏ xuống dòng trước khi dịch.
- Trung vị TTS Sonify cao hơn script cũ khoảng 15% ở mẫu ngắn, 6% ở mẫu dài và 59% ở mẫu nhiều đoạn. Không suy rộng các tỷ lệ này thành mức chênh lệch ổn định trên mọi văn bản.
- So với lần đo trước khi bổ sung ổn định/debug, trung vị TTS Sonify của mẫu dài thay đổi từ 0,531 sang 0,541 giây; mẫu nhiều đoạn từ 0,700 sang 0,716 giây. Hai lần đo mạng khác thời điểm nên không thể dùng chênh lệch này để quy kết chi phí code mới.
- Một microbenchmark cục bộ riêng cho context stage rỗng, trung vị 5 đợt x 1.000 lần: tắt log 0,0010 ms/bước; INFO 0,1091 ms/bước; DEBUG 0,1089 ms/bước. Mỗi bước INFO/DEBUG ghi hai dòng, bao gồm khóa, mở lại file và kiểm tra xoay log. Chi phí này rất nhỏ so với chênh lệch TTS vài trăm ms, nhưng không đo mọi thao tác debug hay tranh chấp khóa khi nhiều tiến trình ghi cùng lúc.

## Giới hạn và chạy lại

TTS hai engine dùng cùng bản dịch Sonify đầu tiên thành công. Tính tạo toàn bộ MP3 và chi phí subprocess/file/log; chưa tính lấy vùng chọn, khởi động CLI, IPC daemon hay phát âm thanh. Mẫu tổng hợp có câu lặp; cache Google không kiểm soát được. Không có lượt làm nóng riêng.

```bash
SONIFY_LOG_FILE=/tmp/sonify-benchmark-stability.log \
uv run python tools/benchmark_legacy.py --rounds 5 \
  --legacy-root /data/IMPORTANT/My-utilities \
  --fast-tts-bin /data/IMPORTANT/lab/fast_tts/target/release/fast-tts \
  --output docs/benchmarks/benchmark-results-stability.json
```

Thêm --debug để benchmark với log chi tiết. Dữ liệu từng lượt: [benchmark-results-stability.json](benchmark-results-stability.json). Kết quả trước cập nhật vẫn nằm trong BENCHMARK-CURRENT.md và benchmark-results-current.json.

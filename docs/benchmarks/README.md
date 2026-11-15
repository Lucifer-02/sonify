# Báo cáo benchmark

Các báo cáo và dữ liệu được giữ theo từng lần đo:

| Báo cáo | Dữ liệu |
| --- | --- |
| [So sánh ban đầu với script cũ](BENCHMARK.md) | [JSON](benchmark-results.json) |
| [Engine ghép đoạn mặc định](BENCHMARK-CURRENT.md) | [JSON](benchmark-results-current.json) |
| [Ổn định và debug](BENCHMARK-STABILITY.md) | [JSON](benchmark-results-stability.json) |
| [Concurrency fast-tts](BENCHMARK-CONCURRENCY.md) | [JSON](benchmark-results-concurrency.json) |
| [Ghi nội dung vùng chọn](BENCHMARK-SELECTION-RECORDING.md) | [JSON](benchmark-results-selection-recording.json) |

Chạy các lệnh trong báo cáo từ thư mục gốc repository. Script nằm trong
`tools/` và mặc định ghi JSON vào `docs/benchmarks/`; dùng `--output` để lưu
lần đo mới vào tệp riêng. Các benchmark dịch/TTS cần mạng và binary bên ngoài;
benchmark ghi nội dung vùng chọn chạy hoàn toàn offline. Xem phương pháp và
giới hạn trong từng báo cáo khi so sánh kết quả.

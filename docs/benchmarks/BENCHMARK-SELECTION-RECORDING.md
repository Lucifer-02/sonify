# Ghi nội dung vùng chọn qua hàng đợi nền

Đo ngày 2026-11-15 trên Python 3.14.4, Linux x86_64. Dữ liệu gốc và thông tin
môi trường nằm trong [JSON](benchmark-results-selection-recording.json).

```bash
uv run python tools/benchmark_selection_recording.py \
  --rounds 5 --events 32 \
  --output docs/benchmarks/benchmark-results-selection-recording.json
```

Benchmark chạy offline, không dùng clipboard, dịch vụ mạng, TTS hay trình phát.
Mỗi mẫu được gọi 160 lần: 5 lượt, mỗi lượt 32 sự kiện. Đo riêng thời gian gọi
`SelectionRecorder.record()` khi tắt và bật ghi. Luồng ghi được xả hết sau mỗi
lượt; thời gian khởi động và xả dữ liệu không nằm trong số đo. Chế độ tắt vẫn
dùng cùng đối tượng recorder để so sánh thao tác nhận sự kiện; đường mặc định
của ứng dụng khi chưa bật ghi còn bỏ qua cả đối tượng này.

| Số ký tự | Trung vị tắt (µs) | Trung vị bật (µs) | p95 bật (µs) |
| ---: | ---: | ---: | ---: |
| 9 | 0.641 | 2.550 | 3.738 |
| 4.000 | 0.311 | 1.403 | 3.091 |
| 64.000 | 0.511 | 1.814 | 2.984 |

Mỗi mẫu bật ghi lưu được đủ 160 sự kiện; không có sự kiện bị bỏ hoặc lỗi ghi.
Việc chuyển sang JSON, tạo mã sự kiện, nhóm theo ngày UTC và ghi file diễn ra
trên luồng nền. Các lô tối đa 32 sự kiện được ghi dưới một khóa file dùng chung
giữa các tiến trình. Với lô chưa đầy, thời gian chờ gom lô là khoảng 250 ms.

Giới hạn và cách diễn giải:

- Đây là chi phí nhận sự kiện trong một phép đo cục bộ, không phải độ trễ của
  toàn bộ tác vụ dịch/đọc hoặc thời gian để dữ liệu bền trên đĩa.
- Chưa đo throughput kéo dài, tranh chấp CPU với luồng JSON khi tải liên tục,
  filesystem mạng, ổ đĩa chậm hoặc cold start.
- Ghi nền vẫn dùng CPU, bộ nhớ và I/O. Mức p95 trên không phải cam kết cho máy
  khác hay mọi kích thước văn bản.
- Hàng đợi và lô đang ghi cùng chịu giới hạn 256 sự kiện hoặc khoảng 8 MiB
  bộ nhớ nội dung. Khi đầy, bỏ sự kiện mới và tăng `dropped`; lỗi lưu trữ tăng
  `failed`. Cả hai bộ đếm được hiển thị qua `--status`.
- Thoát bình thường chờ xả tối đa 1 giây; tắt đột ngột có thể mất dữ liệu chưa
  ghi. Không thực hiện `fsync` trên từng lô.

Kiểm thử hồi quy bao gồm UTF-8 và nhiều dòng, nội dung trùng, đổi ngày UTC,
quyền file, gom lô, xả định kỳ/khi thoát, ổ đĩa bị chặn, giới hạn số lượng và
bộ nhớ, lỗi ghi dở và nhiều tiến trình ghi cùng file. Kiểm thử daemon thật xác
nhận bật/tắt ghi qua IPC hoạt động khi debug tắt.

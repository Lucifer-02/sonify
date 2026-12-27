# Chi tiết hoạt động

## Kiến trúc

- `src/sonify/core/`: dịch, engine đọc và điều phối; không phụ thuộc desktop.
- `src/sonify/platform/`: vùng chọn, phát âm thanh, phím tắt GNOME, client IPC
  nhẹ (`ipc.py`, chạy ở mỗi lần nhấn phím) và daemon Unix socket (`background.py`).
- `src/sonify/cli.py`: ghép các phần trên và xử lý lệnh người dùng.

Tác vụ đi qua `IDLE → EXTRACTING → TRANSLATING → SYNTHESIZING → PLAYING → IDLE`.
Khi hủy, trạng thái là `CANCELLING` trong lúc worker cũ dọn dẹp. Có thể bắt đầu
tác vụ mới từ `CANCELLING`; worker cũ không thay đổi trạng thái của tác vụ mới.

`Orchestrator` nhận hàm lấy văn bản, tạo giọng và phát âm thanh từ bên gọi.
Callback `on_error(job_id, error)` chạy trên worker sau khi trạng thái được dọn;
lỗi dịch là `TranslationError`, lỗi khác là exception. Tác vụ bị hủy không gọi
callback.

## Engine đọc

Mọi engine có cùng giao diện `(text, language, audio, options, cancelled)`. Phần
chung lo tên tệp riêng, dọn tệp dở dang, kiểm tra tệp rỗng, hủy và đổi lỗi sang
`SonifyError`.

`TtsOptions` gồm `engine`, `voice`, `voice_directory` và `settings`. `voice` và
`voice_directory` chỉ áp dụng cho engine hỗ trợ chọn giọng. `settings` chứa cấu
hình riêng của engine, lấy từ biến môi trường khai báo trong `ENGINE_SETTINGS`;
nơi gọi chỉ chuyển tiếp. Mỗi `--toggle` gửi cấu hình kèm yêu cầu, nên thay đổi
có hiệu lực ngay mà không cần khởi động lại daemon.

Để thêm engine: viết hàm tổng hợp, đăng ký vào `BACKENDS` và thêm tên vào
`Engine` trong `core/tts.py`.

- `fast-tts` nhận nguyên bản dịch, tự chuẩn hóa và ghép các đoạn ngắn vào cùng
  request, nên cần bản đã hỗ trợ ghép đoạn mặc định. Văn bản chỉ có một request
  không nhanh hơn khi tăng số job. Âm thanh được tạo ở tốc độ 1.0; `--speed`
  (0.5–2.0, mặc định 2.0) chỉ áp dụng khi phát.
- `offline-tts` và Piper giữ mô hình trong bộ nhớ daemon để lần sau đọc nhanh, nên
  các tác vụ dùng cùng engine chờ nhau tối đa 10 giây rồi báo lỗi.
- `auto` chuyển sang `offline-tts` khi `fast-tts` lỗi vì bất kỳ lý do gì, kể cả thiếu
  binary; `--doctor` cho biết binary có được tìm thấy không. `auto` chỉ chờ
  `fast-tts` 15 giây, vì nó thử lại hơn 100 giây khi mạng nối nhưng mất gói tin.
- `offline-tts` chạy một tiến trình Node.js, dùng vài trăm MB RAM cho đến khi daemon
  dừng. Hủy lúc đang tổng hợp sẽ dừng tiến trình này; lần sau mất vài giây nạp lại.
  Các biến `OFFLINE_TTS_*` của nó được đọc từ môi trường của daemon, không gửi theo
  yêu cầu. Tiếng Việt mặc định dùng giọng `vic`; mã `en` dùng giọng `en-us`.
- `offline-tts` phát ngay khi có đoạn âm thanh đầu tiên. Engine vẫn ghi ra file ở tốc
  độ tối đa; một luồng riêng chuyển file đang lớn dần sang stdin của trình phát, nên
  engine rảnh sớm và hủy lúc chỉ còn phát không phải nạp lại. Engine khác muốn phát
  sớm thì gọi `on_start` sau khi ghi đoạn đầu; `auto` không cho engine online làm vậy
  vì đã phát thì không thể đổi engine.
- Trình phát ưu tiên `mpv`, sau đó `ffplay`.

## Dịch

Thứ tự dịch vụ: endpoint JSON của Google, trang Google mobile, rồi MyMemory. Chỉ
phần bị lỗi được dịch lại bằng dịch vụ sau; nhận diện ngôn ngữ cục bộ chỉ dùng khi
cần MyMemory. Bản dịch từ MyMemory có thể khác cách dùng từ của Google.

- Mỗi đoạn tối đa 4500 byte UTF-8 (MyMemory: 450). Ưu tiên cắt ở cuối đoạn văn
  hoặc cuối câu, sau đó ở khoảng trắng; giữ nguyên xuống dòng.
- Daemon giữ tối đa 4 HTTP session nhàn rỗi, mỗi session một tác vụ, đóng sau 60
  giây vì Google bỏ kết nối nhàn rỗi trong khoảng 2–4 phút mà không báo.
- Cache trong RAM giữ 128 bản dịch thành công, mỗi bản tối đa 64 KiB, hết hạn sau
  10 phút. Các lần chạy CLI riêng không chia sẻ cache.
- Endpoint JSON không chính thức và key đi kèm có thể ngừng hoạt động. Ghi đè key
  bằng `SONIFY_GOOGLE_NEW_API_KEY`.

## Vùng chọn

`--selection-backend auto` dùng `wl-paste` trên Wayland; trên X11 dùng `xclip`, sau
đó `xsel`. Wayland cần compositor và ứng dụng hỗ trợ primary selection. Sonify báo
lỗi thay vì lấy clipboard thường, vì nội dung đó có thể khác văn bản vừa bôi đen.

## Daemon và hủy tác vụ

- Hủy ngăn các request tiếp theo; request HTTP đang chạy vẫn phải kết thúc hoặc hết
  timeout. Piper dừng sau câu đang tổng hợp. Trình phát và `fast-tts` được
  terminate, kill nếu cần và thu hồi tiến trình.
- Tối đa 4 worker chưa kết thúc; vượt giới hạn thì yêu cầu mới báo bận.
- Daemon từ chối yêu cầu sai định dạng hoặc lớn hơn 1 MB. Lỗi của một client không
  làm dừng server.
- Client không gửi lại `toggle` khi mất phản hồi, vì tác vụ có thể đã bắt đầu. Kiểm
  tra `--status` trước khi nhấn lại.
- Lỗi trong `--status` chỉ nằm trong RAM, bị xóa khi bắt đầu tác vụ mới.

## Log

Log chỉ được ghi khi có `--debug` hoặc `SONIFY_DEBUG=1`, mặc định tại
`~/.local/state/sonify/sonify.log` (theo `XDG_STATE_HOME`); đổi vị trí bằng
`SONIFY_LOG_FILE`. File có quyền `0600`, xoay ở khoảng 1 MB và giữ 3 bản cũ.

Log gồm trạng thái, thời gian từng bước, dịch vụ dự phòng, mã thoát và phần cuối
stderr của trình phát; không chứa văn bản hay URL dịch. `--debug --toggle` bật log
cho daemon đang chạy, lần `--toggle` không có `--debug` sẽ tắt.

## Ghi nội dung vùng chọn

Bật bằng `--record-selections` hoặc `SONIFY_RECORD_SELECTIONS=1`, độc lập với debug.
Lựa chọn được lưu trong phím tắt và gửi theo mỗi `--toggle`; lần không có cờ sẽ
ngừng ghi.

Dữ liệu nằm trong `~/.local/state/sonify/usage/selections-YYYY-MM-DD.jsonl` (theo
`XDG_STATE_HOME`, chia theo ngày UTC). Đổi thư mục bằng `SONIFY_USAGE_DIR` rồi khởi
động lại daemon. File có quyền `0600` và không tự xóa.

Mỗi dòng gồm `schema_version`, `event_id`, `timestamp` (UTC), `backend`, `text` và
`characters`. Văn bản được lưu đầy đủ, kể cả các lần chọn trùng hoặc khi dịch thất
bại sau đó. `--text` và `--speak-text` không tạo bản ghi.

Việc ghi chạy nền theo lô, không làm chậm dịch hay đọc. Hàng đợi giới hạn 256 sự
kiện hoặc khoảng 8 MiB; vượt giới hạn thì bỏ sự kiện mới. `--status` hiển thị các
bộ đếm `pending`, `written`, `dropped` và `failed`. Khi thoát, Sonify chờ ghi nốt
tối đa 1 giây; tắt đột ngột có thể mất phần chưa ghi. Xem
[chi phí ghi](benchmarks/BENCHMARK-SELECTION-RECORDING.md).

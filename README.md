# Sonify

Sonify dịch đoạn văn bản đang bôi đen trên desktop X11 hoặc Wayland và đọc bản dịch bằng giọng nói. Mặc định dịch sang tiếng Việt. Phần dịch dùng endpoint JSON Google từ công cụ cũ, dự phòng bằng trang Google mobile rồi MyMemory cho những đoạn bị lỗi. Phần đọc mặc định dùng `fast-tts` online; gTTS online và Piper offline là các lựa chọn khác. Không cần API key hay tài khoản trả phí. Dịch và TTS mặc định cần Internet; bước TTS có thể chạy offline sau khi tải giọng Piper.

## Cấu trúc

- `src/sonify/core/`: lỗi dùng chung, nhận diện và dịch ngôn ngữ, chọn engine TTS, gọi binary `fast-tts`, và state machine điều phối `IDLE → EXTRACTING → TRANSLATING → SYNTHESIZING → PLAYING → IDLE`. Khi hủy, controller chuyển sang `CANCELLING` trong lúc worker cũ dọn dẹp, rồi về `IDLE`. Có thể bắt đầu tác vụ mới từ `CANCELLING`; worker cũ không thay đổi trạng thái của tác vụ mới.
- `src/sonify/platform/`: đọc primary selection bằng `wl-paste`, `xclip` hoặc `xsel`; phát âm thanh, tải và lưu giọng, cài phím tắt GNOME, client IPC nhẹ (`ipc.py`, chạy ở mỗi lần nhấn phím) và tiến trình nền dùng Unix socket (`background.py`).
- `src/sonify/cli.py`: ghép các chức năng trên và xử lý lệnh người dùng.
- `tests/`: kiểm thử bằng `unittest`; `tools/`: script benchmark.
- `docs/benchmarks/`: báo cáo và dữ liệu benchmark đã lưu.

### Dùng lõi độc lập

`sonify.core` không cần X11, Wayland, GNOME hay daemon. Có thể gọi dịch và
tạo tệp âm thanh từ ứng dụng Python khác; ứng dụng tự cung cấp văn bản, thư mục
đầu ra và cách phát âm thanh:

```python
from pathlib import Path
from sonify.core import translator, tts
from sonify.core.result import Err

result = translator.translate("Hello world", target="vi", source="en")
if isinstance(result, Err):
    raise RuntimeError(result.error.message)
audio = tts.synthesize(result.value, "vi", Path("."), tts.TtsOptions("fast-tts"))
print(audio)  # Đường dẫn MP3; ứng dụng quyết định cách phát.
```

Mọi engine dùng chung một giao diện: `synthesize(text, language, output_dir,
options, cancelled=...)`. `TtsOptions` gồm `engine`, `voice`, `voice_directory` và
`settings`; `voice` và `voice_directory` chỉ áp dụng cho engine hỗ trợ chọn giọng. Engine nào cũng ném `SonifyError`
khi lỗi hoặc bị hủy và không để lại tệp dở dang. Cấu hình riêng của từng
engine lấy từ biến môi trường, khai báo trong `ENGINE_SETTINGS`, và đi trong
`settings` nên nơi gọi không cần biết tên từng mục. Để thêm engine, viết một hàm tổng hợp, đăng
ký vào `BACKENDS` và thêm tên vào `Engine` trong `core/tts.py`.

Mỗi lần tạo giọng trả về một tệp có tên riêng trong thư mục đầu ra đã tồn tại;
ứng dụng gọi chịu trách nhiệm xóa tệp sau khi dùng. `fast-tts` dọn văn bản tạm
khi hoàn tất hoặc thất bại. Để nhận lỗi từ `Orchestrator`, truyền callback
`on_error(job_id, error)`; callback chạy trên worker, sau khi trạng thái được dọn
dẹp. Lỗi dịch là `TranslationError`, lỗi khác là exception. Tác vụ bị hủy không
gọi callback này; ứng dụng cần tự đồng bộ callback với giao diện của mình.

Các engine vẫn cần dependency riêng: `fast-tts` cần binary và mạng, gTTS cần
mạng, còn Piper cần mô hình và `voice_directory` phù hợp. Lõi điều phối nhận
các hàm lấy văn bản và phát âm thanh từ bên gọi; tích hợp desktop nằm trong
`sonify.platform`.

## Cài đặt và sử dụng

Yêu cầu Python 3.14+, [`uv`](https://docs.astral.sh/uv/), binary `fast-tts` (mặc định), `ffplay` hoặc `mpv`, và một công cụ đọc vùng chọn: `wl-paste` từ gói `wl-clipboard` trên Wayland, hoặc `xclip` hay `xsel` trên X11. Nếu hai repository nằm cạnh nhau, trên GNOME chạy:

```bash
uv sync
cargo build --release --manifest-path ../fast_tts/Cargo.toml
SONIFY_FAST_TTS_BIN=../fast_tts/target/release/fast-tts uv run sonify --install-hotkey
```

Sau đó bôi đen văn bản trong ứng dụng và nhấn **F3**. Phím tắt khởi động Sonify chạy nền và bắt đầu dịch, đọc. Nhấn lại trong lúc đang dịch, tạo giọng nói hoặc phát âm thanh để **hủy tác vụ và ngắt âm thanh**. Khi đọc xong, tiến trình nền vẫn chờ lần nhấn tiếp theo. Chạy `uv run sonify --status` để xem trạng thái, hoặc `uv run sonify --stop-daemon` để tắt nó. Chạy `uv run sonify --version` để xem phiên bản.

Sonify đọc primary selection mà không thay đổi clipboard, tự nhận diện ngôn ngữ nguồn, dịch sang tiếng Việt và phát âm thanh. Chế độ `auto` dùng `wl-paste` trên Wayland; trên X11 dùng `xclip` nếu có, sau đó đến `xsel`. Có thể chọn công cụ cụ thể, ví dụ `uv run sonify --selection-backend xsel --no-play`; khi cài phím tắt, thêm `--selection-backend xsel` để lưu lựa chọn đó. Trên Wayland, compositor và ứng dụng đang chọn văn bản cần hỗ trợ primary selection. Sonify báo lỗi nếu không đọc được vùng chọn này; công cụ không tự lấy clipboard thông thường vì nội dung đó có thể khác văn bản vừa bôi đen.

Để dùng TTS offline hoặc dự phòng cho chế độ `auto`, chạy `uv run sonify --download-voice` một lần khi còn Internet. Mô hình tiếng Việt `vi_VN-vais1000-medium` khoảng 63 MB được lưu trong `~/.local/share/sonify/voices/`. Kiểm tra riêng bằng `uv run sonify --speak-text 'Xin chào Việt Nam' --tts-engine piper`.

Mặc định Sonify dùng `fast-tts` trực tuyến. Chọn `gtts` để dùng gTTS; chế độ `auto` (`--tts-engine auto`) thử gTTS trước và chuyển sang Piper nếu tạo giọng online thất bại, với điều kiện đã tải mô hình Piper. Chọn `piper` để bước TTS không dùng mạng, ví dụ `uv run sonify --tts-engine piper --install-hotkey`.

CLI chọn engine bằng `--tts-engine fast-tts|gtts|piper|auto`. Các tên nhóm cũ
`--tts-provider online` và `--tts-provider offline` được thay bằng
`--tts-engine gtts` và `--tts-engine piper`. Phím tắt đã cài có các tùy chọn cũ
cần cài lại; chạy `uv run sonify --stop-daemon` sau khi cập nhật để daemon nhận
request với tên engine mới.

Các cờ `--fast-tts-bin` và `--fast-tts-jobs` cũng đã bị bỏ, thay bằng
`SONIFY_FAST_TTS_BIN` và `SONIFY_FAST_TTS_JOBS`. Phím tắt đã cài với hai cờ này
sẽ không chạy cho đến khi cài lại bằng `--install-hotkey`.

### Engine fast-tts

[`fast_tts`](../fast_tts/) là engine online mặc định, tạo MP3 bằng Google Translate TTS. Sonify tìm `fast-tts` trong `PATH`; có thể chỉ rõ binary bằng biến môi trường `SONIFY_FAST_TTS_BIN`.

```bash
export SONIFY_FAST_TTS_BIN=../fast_tts/target/release/fast-tts
uv run sonify --speak-text 'Xin chào Việt Nam'
uv run sonify --install-hotkey
```

Sonify gọi `fast-tts --jobs 8` mặc định (trước đây engine tự dùng 4). Đổi
concurrency bằng `SONIFY_FAST_TTS_JOBS`, phạm vi 1–32. `--install-hotkey` lưu
`SONIFY_FAST_TTS_BIN`, `SONIFY_FAST_TTS_JOBS`, `SONIFY_TTS_TIMEOUT` và
`SONIFY_VOICE_DIR` đang đặt vào lệnh phím tắt. Mỗi lần `--toggle` gửi các giá trị
này kèm yêu cầu, nên thay đổi có hiệu lực ngay mà không cần khởi động lại daemon.
Text ngắn chỉ có một request không được lợi từ tăng jobs; engine giới hạn số
worker theo số chunk thực tế.

```bash
SONIFY_FAST_TTS_JOBS=8 uv run sonify --speak-text 'Xin chào Việt Nam'
SONIFY_FAST_TTS_JOBS=16 uv run sonify --install-hotkey
uv run python tools/benchmark_tts_jobs.py --jobs 4 8 16 --rounds 5
```

Benchmark concurrency dùng cùng text tiếng Việt cho các engine, đổi thứ tự
chạy mỗi lượt và không phát audio. Script `tools/benchmark_legacy.py` cũng nhận
`--fast-tts-jobs`; mặc định tắt log, thêm `--debug` để đo với log chi tiết.

Sonify dùng tốc độ phát `--speed` hiện có sau khi `fast-tts` tạo MP3 ở tốc độ 1.0, nên không tăng tốc hai lần. Khi chạy qua tiến trình nền, nhấn lại phím tắt sẽ dừng tiến trình `fast-tts` đang tổng hợp. Chế độ `auto` vẫn chỉ thử gTTS rồi Piper.

Nếu Sonify đang chạy nền từ trước khi cập nhật mã, chạy `uv run sonify --stop-daemon` để lần nhấn phím tắt tiếp theo khởi động tiến trình với engine mới.

Có thể đổi giữa `ffplay` và `mpv` bằng cách cài trình phát mong muốn; Sonify ưu tiên `mpv`, dự phòng bằng `ffplay`. Tốc độ phát mặc định là 2×; dùng `--speed 1.0` để nghe ở tốc độ thường. Phạm vi hỗ trợ là 0.5–2.0.

Để dùng ngôn ngữ khác hoặc cài lại phím tắt F3, chạy:

```bash
SONIFY_FAST_TTS_BIN=../fast_tts/target/release/fast-tts uv run sonify --to en --install-hotkey --binding F3
```

Giọng Piper mặc định có tên cho `vi` và `en`; cần tải giọng tương ứng bằng `--download-voice` trước khi dùng offline. `--voice` dùng với engine hỗ trợ chọn giọng (hiện chỉ có Piper), để chọn mô hình đã tải hoặc đường dẫn `.onnx`. gTTS dùng mã ngôn ngữ từ `--to`. Có thể thử dịch không phát âm bằng `uv run sonify --text 'Hello world' --no-play`. `--no-play` chỉ dùng khi dịch ở tiền cảnh; Sonify báo lỗi nếu kết hợp với `--speak-text`, `--toggle` hoặc `--install-hotkey`. Nếu nhận diện sai ngôn ngữ nguồn, dùng `--from en`.

Nếu không dùng GNOME, tạo phím tắt trong cài đặt desktop với lệnh tuyệt đối `env SONIFY_FAST_TTS_BIN=/đường/dẫn/fast-tts /đường/dẫn/sonify/.venv/bin/sonify --toggle --to vi`. Trên GNOME, lệnh `--install-hotkey` chỉ thay đổi mục phím tắt tên `sonify`, giữ các mục phím tắt khác.

## Cách xử lý bản dịch

Google nhận tối đa 4500 byte UTF-8 mỗi đoạn và tự nhận diện ngôn ngữ khi dùng
`--from auto`. Sonify ưu tiên chia tại đoạn văn hoặc cuối câu, rồi mới đến khoảng
trắng; giữ xuống dòng và khoảng cách giữa các phần. Câu dài quá giới hạn vẫn cần
chia nhỏ. Có thể dùng `--from en` để chỉ rõ ngôn ngữ nguồn.

Một HTTP session được dùng cho toàn bộ tác vụ để tái sử dụng kết nối. Daemon giữ tối đa 4 session nhàn rỗi để dùng lại giữa các lần nhấn phím, bỏ qua bước bắt tay TLS; mỗi session chỉ được một tác vụ dùng tại một thời điểm và bị đóng nếu nhàn rỗi quá 60 giây (đo thực tế: Google bỏ kết nối nhàn rỗi trong khoảng 2–4 phút mà không báo). Lần chạy CLI riêng vẫn tạo session mới. Google thử endpoint JSON
`translate-pa.googleapis.com/v1/translate` trước, rồi trang mobile khi JSON lỗi.
Nếu cả hai lỗi, chỉ phần đó được dịch lại bằng MyMemory (đoạn tối đa 450 byte); nhận diện
ngôn ngữ cục bộ chỉ dùng khi cần fallback. Các phần đã thành công được giữ lại.
Kết quả fallback có thể khác cách dùng từ của Google.

Tiến trình giữ tối đa 128 bản dịch thành công trong RAM, mỗi bản tối đa 64 KiB
cho tổng đầu vào và đầu ra, hết hạn sau 10 phút. Cache phân biệt cả ngôn ngữ
nguồn và đích, không lưu lỗi và không ghi ra đĩa. Cache hữu ích khi dùng phím tắt
qua tiến trình nền; các lần chạy CLI riêng không chia sẻ cache.

Endpoint JSON dùng key tương thích từ script cũ; có thể ghi đè bằng biến môi
trường `SONIFY_GOOGLE_NEW_API_KEY`. Endpoint này không chính thức và key có thể
ngừng hoạt động. Trang Google mobile dự phòng cũng phụ thuộc định dạng HTML.
Sonify ghép đầy đủ các đoạn JSON, kiểm tra kết quả và không in URL chứa key. Chưa có đánh giá chất lượng trên bộ mẫu dịch hoặc benchmark mạng để
khẳng định bản dịch tốt hơn hay nhanh hơn bao nhiêu.

## Phát triển

API dịch trả về `Ok(value)` khi thành công hoặc `Err(TranslationError)` khi thất bại.
Lỗi có `code` và `message`; bên gọi kiểm tra `isinstance(result, Err)` trước khi
lấy `result.value`. Lỗi đầu vào, mạng và phản hồi dịch được trả dưới dạng giá trị;
exception của thư viện HTTP được chuyển thành `Err` tại nơi gọi dịch vụ.
CLI báo lỗi và thoát với mã 1; tiến trình nền báo lỗi, trở về `IDLE` và bỏ qua TTS.

Chạy `uv run ruff format .` để định dạng, `uv run ruff check .` để kiểm tra lint, `uv run ty check` để kiểm tra kiểu, và `uv run python -m unittest discover -s tests` để chạy tests. Xây gói bằng `uv build`.

## Benchmark với script cũ

Các báo cáo và dữ liệu đã lưu nằm trong [docs/benchmarks](docs/benchmarks/README.md).

Chạy riêng bước dịch và tạo MP3, không phát âm thanh:

```bash
uv run python tools/benchmark_legacy.py --rounds 5 \
  --legacy-root /data/IMPORTANT/My-utilities \
  --fast-tts-bin ../fast_tts/target/release/fast-tts \
  --include-preserved-fast-tts --output docs/benchmarks/benchmark-results-current.json
```

Script dùng `myLib/translate.py` (`google_new`) và binary `new_lang_tool` của
script cũ, so với translator của Sonify và engine `fast-tts`. Có ba mẫu: ngắn,
dài, và 20 đoạn ngắn. Xóa cache dịch của Sonify trước mỗi lượt, đảo thứ tự chạy
ở lượt chẵn, báo trung vị, min/max và số lượt lỗi. Hai engine TTS nhận cùng bản
dịch; mọi chi phí gọi binary và tạo MP3 đều được tính. File JSON chứa từng phép
đo và kiểm tra hai bản dịch có giống nhau không. Không tính lấy vùng chọn, khởi
động CLI hay phát âm thanh. Kết quả phụ thuộc mạng và cache phía dịch vụ.

Sonify truyền nguyên bản dịch cho `fast-tts`; engine xử lý chuẩn hóa và mặc định
ghép câu từ các đoạn ngắn vào cùng request khi đủ chỗ. Cần dùng bản `fast-tts`
đã hỗ trợ ghép đoạn mặc định; build lại release binary nếu đang dùng bản cũ.
Bản dịch hiển thị vẫn giữ xuống dòng; nhịp nghỉ của giọng đọc có thể thay đổi.
Tùy chọn `--include-preserved-fast-tts` đo thêm engine với `--preserve-paragraphs`
để so sánh với chế độ giữ ranh giới đoạn. Tên cũ `--include-unbatched-fast-tts`
vẫn được chấp nhận như alias. Sau khi cập nhật, dùng `uv run sonify --stop-daemon` để
phím tắt khởi động lại daemon với mã mới.

## Chẩn đoán khi gặp vấn đề

Kiểm tra Python, engine, trình phát, công cụ lấy vùng chọn, mô hình Piper,
đường dẫn socket/log và trạng thái daemon mà không gọi mạng:

```bash
SONIFY_FAST_TTS_BIN=../fast_tts/target/release/fast-tts uv run sonify --doctor
uv run sonify --log-path
```

Mặc định Sonify không ghi log ra file. Khi bật `--debug` hoặc
`SONIFY_DEBUG=1`, log được ghi tại `~/.local/state/sonify/sonify.log` (hoặc theo
`XDG_STATE_HOME`). Log gồm PID, mã tác vụ ở tên thread, trạng thái, thời gian
lấy vùng chọn/dịch/tạo giọng/phát, fallback dịch và mã thoát tiến trình. Khi
trình phát lỗi, phần cuối stderr được đưa vào log. File log có quyền `0600`,
xoay ở khoảng 1 MB và giữ tối đa 3 bản cũ; các tiến trình dùng khóa chung khi
xoay log. Nội dung text và URL dịch không được ghi vào log; stack debug chỉ
chứa tên file, dòng và hàm. Ghi đè vị trí log bằng `SONIFY_LOG_FILE`.

Để lưu nội dung vùng chọn phục vụ phân tích sử dụng, bật riêng
`--record-selections` hoặc `SONIFY_RECORD_SELECTIONS=1`; không cần bật debug:

```bash
uv run sonify --record-selections --no-play
uv run sonify --record-selections --toggle
uv run sonify --record-selections --install-hotkey
```

Dữ liệu nằm riêng trong
`~/.local/state/sonify/usage/selections-YYYY-MM-DD.jsonl` (hoặc theo
`XDG_STATE_HOME`), chia file theo ngày UTC của sự kiện. Đổi thư mục bằng
`SONIFY_USAGE_DIR`; `--doctor` hiển thị thư mục này. Daemon kế thừa thư mục khi
khởi động, nên restart sau khi thay đổi. `--record-selections` được lưu trong
phím tắt và gửi qua request toggle. Lần toggle tiếp theo không có cờ này hoặc
biến môi trường sẽ ngừng nhận sự kiện mới; các sự kiện đã nhận vẫn được ghi.
`--status` và `--doctor` không thay đổi lựa chọn ghi nội dung.

Mỗi dòng JSON gồm `schema_version`, `event_id`, `timestamp` (UTC), `backend`,
`text` và `characters`. Nội dung được lưu đầy đủ sau khi bỏ khoảng trắng
đầu/cuối, giữ tiếng Việt và xuống dòng khi đọc lại JSON; các lần chọn trùng
được giữ để thống kê tần suất. Chỉ những lần lấy vùng chọn thành công được ghi,
kể cả khi dịch/TTS sau đó thất bại. `--text` và `--speak-text` không tạo bản ghi.
File có quyền `0600`, ghi nối tiếp và không tự xóa; thư mục mới có quyền `0700`.

Luồng xử lý chỉ đưa sự kiện vào hàng đợi. Luồng nền chuyển sang JSON và ghi
theo lô tối đa 32 sự kiện hoặc sau khoảng 250 ms khi lưu trữ đáp ứng được.
Hàng đợi và lô đang ghi dùng chung giới hạn 256 sự kiện hoặc khoảng 8 MiB
bộ nhớ nội dung. Nếu vượt giới hạn, sự kiện mới bị bỏ và tăng bộ đếm `dropped`;
không cắt ngắn nội dung. Lỗi ghi tăng `failed` và không làm gián đoạn dịch/đọc.
`--status` hiển thị `enabled`, `pending`, `written`, `dropped` và `failed`;
các bộ đếm này chỉ tồn tại trong tiến trình daemon hiện tại.

Khi thoát bình thường, CLI và daemon chờ xả dữ liệu tối đa 1 giây. Tắt đột ngột
hoặc vượt thời gian chờ có thể mất phần chưa ghi. Không gọi `fsync` mỗi lô;
đây là dữ liệu phân tích, không phải nhật ký bảo đảm ghi bền sau sự cố nguồn.
Benchmark riêng cho chi phí đưa vào hàng đợi nằm trong
[báo cáo ghi nội dung](docs/benchmarks/BENCHMARK-SELECTION-RECORDING.md).

Khi tác vụ nền thất bại, `--status` hiển thị lỗi gần nhất ngay cả khi không bật
debug. Ví dụ, thay vì chỉ `idle`, kết quả có thể là:

```text
idle
last error: Không đọc được đoạn đang bôi đen bằng xclip.
```

Lỗi chỉ được giữ trong RAM và được xóa khi bắt đầu tác vụ mới hoặc khởi động lại
daemon. Tác vụ bị hủy không tạo thông báo lỗi này.

Bật debug để thêm thông tin chunk/cache, chuyển trạng thái và vị trí lỗi:

```bash
uv run sonify --debug --text 'Hello world' --no-play
uv run sonify --debug --speak-text 'Xin chào'
uv run sonify --debug --toggle
```

Có thể dùng `SONIFY_DEBUG=1`. Với phím tắt, thêm `--debug` vào lệnh
`--install-hotkey` hiện có để lưu lựa chọn. Yêu cầu `--debug --toggle` cũng bật
log debug cho daemon đang chạy. Lần `--toggle` tiếp theo không có debug sẽ
tắt ghi file log cho daemon; log cũ được giữ lại.
CLI gửi lựa chọn debug trong request toggle; `--status` và `--doctor` không
thay đổi lựa chọn đó. Chỉ đặt `SONIFY_LOG_FILE` không tự bật logging.

Khi không nghe âm thanh, lần lượt tách các bước:

1. `--doctor` kiểm tra thiếu binary/module/mô hình và kết nối daemon.
2. `--text 'Hello world' --no-play --debug` kiểm tra dịch độc lập.
3. `--speak-text 'Xin chào' --debug` kiểm tra TTS và trình phát.
4. Nếu ba bước trên chạy được, thử vùng chọn bằng `--no-play --debug` và đọc
   dòng `selection backend=...` trong log.

`fast-tts` có giới hạn tổng thời gian chạy mặc định 180 giây. Đổi bằng
`SONIFY_TTS_TIMEOUT`, ví dụ `SONIFY_TTS_TIMEOUT=60`; giá trị phải hữu hạn và
lớn hơn 0. Giá trị được gửi theo từng yêu cầu, không cần restart daemon.
Hủy tác vụ sẽ ngăn các request dịch/gTTS tiếp theo; request HTTP đang chạy
vẫn cần kết thúc hoặc hết timeout. Với Piper, hủy có
hiệu lực sau câu đang tổng hợp; không cưỡng bức dừng thread đang chạy mô hình. Trình phát và
`fast-tts` được terminate, kill nếu cần và thu hồi tiến trình.

Tác vụ chờ mô hình Piper dùng chung sẽ kiểm tra hủy mỗi 0,1 giây và báo lỗi
nếu chờ quá 10 giây. `fast-tts` và gTTS không phải chờ khóa Piper;
chế độ `auto` chỉ chờ khi đã chuyển sang Piper. Daemon giữ
tối đa 4 worker chưa kết thúc để tránh tích lũy thread khi nhấn phím liên tục;
khi đạt giới hạn, yêu cầu mới báo bận. Việc khởi chạy player không giữ khóa
điều khiển; nếu hủy đúng lúc player đang khởi chạy, worker sẽ thu hồi player
ngay khi hàm khởi chạy trả về.

Daemon từ chối request sai kiểu, tốc độ/engine không hợp lệ và payload quá
1 MB; lỗi một client không làm dừng server. Client không gửi lại `toggle`
khi đã gửi yêu cầu nhưng mất phản hồi, vì tác vụ có thể đã bắt đầu. Khi gặp
trường hợp này, kiểm tra `--status`, `--doctor` và log trước khi nhấn lại.

Sau khi cập nhật mã, chạy `uv run sonify --stop-daemon` để lần dùng tiếp theo
khởi động daemon mới. Để gửi thông tin debug, lấy kết quả `--doctor` cùng đoạn
log quanh thời điểm lỗi. Không cần gửi nguyên văn text đang đọc.

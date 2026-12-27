# Sonify

Bôi đen văn bản trên desktop Linux (X11 hoặc Wayland), nhấn **F3** để nghe bản
dịch tiếng Việt. Không cần API key. Dịch luôn cần Internet; bước đọc có thể chạy
offline.

## Cài đặt

Yêu cầu:

- Python 3.13+ và [`uv`](https://docs.astral.sh/uv/)
- [`fast-tts`](../fast_tts/) để đọc online
- Node.js 18.3+ để đọc offline khi mất mạng
- `mpv` hoặc `ffplay`
- `wl-paste` (gói `wl-clipboard`) trên Wayland, `xclip` hoặc `xsel` trên X11

```bash
uv sync
cargo build --release --manifest-path ../fast_tts/Cargo.toml
SONIFY_FAST_TTS_BIN=../fast_tts/target/release/fast-tts uv run sonify --install-hotkey
```

Không dùng GNOME thì tự tạo phím tắt với lệnh:
`env SONIFY_FAST_TTS_BIN=/đường/dẫn/fast-tts /đường/dẫn/sonify/.venv/bin/sonify --toggle`.

Sau khi cập nhật mã, chạy `uv run sonify --stop-daemon`; lần nhấn F3 tiếp theo sẽ
khởi động bản mới. Phím tắt cài với `--fast-tts-bin`, `--fast-tts-jobs` hoặc
`--tts-provider` cần cài lại vì các cờ này đã bị bỏ.

## Sử dụng

Nhấn F3 để đọc, nhấn lại để hủy. Sonify đọc vùng bôi đen (primary selection) và
không thay đổi clipboard.

```bash
uv run sonify --text 'Hello world' --no-play        # chỉ dịch
uv run sonify --speak-text 'Xin chào'               # chỉ đọc
uv run sonify --to en --speed 1.0 --install-hotkey  # lưu tùy chọn vào phím tắt
uv run sonify --status                              # trạng thái và lỗi gần nhất
uv run sonify --help                                # mọi tùy chọn
```

### Engine đọc

Chọn bằng `--tts-engine`:

| Engine | Mạng | Ghi chú |
| --- | --- | --- |
| `auto` | tùy | Mặc định: `fast-tts`, lỗi thì dùng `offline-tts` |
| `fast-tts` | có | |
| `gtts` | có | |
| `offline-tts` | không | Giọng Google chạy trên máy, qua [offline-tts](https://github.com/Lucifer-02/offline-tts) |
| `piper` | không | |

Engine offline cần tải giọng trước khi mất mạng và cho chọn giọng bằng `--voice`:

```bash
uv run sonify --download-voice                       # offline-tts, tiếng Việt
uv run sonify --tts-engine piper --download-voice    # Piper
```

Cấu hình riêng của engine đặt bằng biến môi trường. `--install-hotkey` lưu các
biến đang đặt vào phím tắt.

| Biến | Ý nghĩa |
| --- | --- |
| `SONIFY_FAST_TTS_BIN` | Đường dẫn `fast-tts`; mặc định tìm trong `PATH` |
| `SONIFY_FAST_TTS_JOBS` | Số request song song, 1–32; mặc định 8 |
| `SONIFY_TTS_TIMEOUT` | Giới hạn thời gian chạy `fast-tts`; mặc định 180 giây, với `auto` là 15 giây |
| `SONIFY_VOICE_DIR` | Thư mục giọng Piper; mặc định `~/.local/share/sonify/voices` |

## Khi gặp lỗi

1. `uv run sonify --status` xem lỗi gần nhất của phím tắt.
2. `uv run sonify --doctor` kiểm tra binary, module, giọng và daemon, không gọi mạng.
3. Thử riêng từng bước bằng `--text ... --no-play` và `--speak-text ...`.
4. Thêm `--debug` để ghi log; xem vị trí file bằng `--log-path`. Log không chứa
   nội dung văn bản.

`--record-selections` lưu nội dung các vùng bôi đen vào máy để phân tích sử dụng;
mặc định tắt. Xem [định dạng và vị trí lưu](docs/internals.md#ghi-nội-dung-vùng-chọn).

## Dùng như thư viện

`sonify.core` không phụ thuộc desktop:

```python
from pathlib import Path
from sonify.core import translator, tts
from sonify.core.result import Err

result = translator.translate("Hello world", target="vi", source="en")
if isinstance(result, Err):
    raise RuntimeError(result.error.message)
audio = tts.synthesize(result.value, "vi", Path("."), tts.TtsOptions("fast-tts"))
```

Dịch trả về `Ok` hoặc `Err`; mọi engine đọc ném `SonifyError` khi lỗi hoặc bị hủy.
Bên gọi tự phát và xóa tệp âm thanh.

## Phát triển

```bash
uv run python -m unittest discover -s tests
uv run ruff check . && uv run ruff format --check . && uv run ty check
```

- [Chi tiết hoạt động](docs/internals.md): kiến trúc, dịch, daemon, log
- [Benchmark](docs/benchmarks/README.md)
- [Chứng minh Lean](proofs/README.md)

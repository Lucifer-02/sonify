# So sánh Sonify với speak_translated_faster.py

Đây là kết quả lịch sử trước khi `fast-tts` hỗ trợ ghép đoạn mặc định. Sonify
hiện truyền nguyên text cho engine, không gộp khoảng trắng trong Python.
Script benchmark hiện dùng `--include-preserved-fast-tts` để đo thêm chế độ
`--preserve-paragraphs`; không ghi đè dữ liệu cũ khi so sánh phiên bản mới.

Đo ngày 2026-10-01 trên cùng máy, 5 lượt cho mỗi mẫu và engine. Thời gian dưới
đây là trung vị, đơn vị giây. Toàn bộ 75 phép đo thành công.

## Dịch

| Mẫu | Ký tự đầu vào | Script cũ: google_new | Sonify |
| --- | ---: | ---: | ---: |
| Ngắn | 28 | 0,159 | 0,132 |
| Dài, liền mạch | 1.091 | 0,135 | 0,153 |
| 20 đoạn ngắn | 1.138 | 0,150 | 0,150 |

Chưa thấy độ trễ dịch tăng đáng kể trong bộ mẫu này. Hai bản dịch giống nhau
ở mọi lượt của mẫu ngắn và dài. Mẫu nhiều đoạn cho kết quả khác nhau: script
cũ thay CR/LF bằng khoảng trắng trước khi dịch, Sonify giữ chúng. Đây là so sánh
hành vi thực tế của hai đường dịch, không phải so sánh chất lượng bản dịch.

## Tạo MP3 (TTS)

| Mẫu | Script cũ: new_lang_tool | Sonify trước sửa | Sonify sau sửa |
| --- | ---: | ---: | ---: |
| Ngắn | 0,272 | 0,258 | 0,212 |
| Dài, liền mạch | 0,594 | 0,529 | 0,559 |
| 20 đoạn ngắn | 0,548 | 1,310 | 0,687 |

Ở mẫu nhiều đoạn, đường TTS trước sửa chậm khoảng 2,39 lần script cũ. Sau sửa,
trung vị giảm khoảng 48%, nhưng vẫn cao hơn script cũ khoảng 25% trong lần đo
này. Không có khác biệt lớn tương tự ở mẫu liền mạch.

Ở phiên bản được đo, `fast-tts` gửi request riêng cho từng đoạn, kể cả khi nhiều
đoạn ngắn có thể nằm trong một request. Sonify khi đó gộp khoảng trắng chỉ ở đầu vào TTS, giữ bản
dịch hiển thị. Giọng đọc không còn khoảng nghỉ riêng theo dòng trống.

## Phương pháp và giới hạn

- Gọi trực tiếp hàm dịch cũ trong `myLib/translate.py`, đúng provider
  `google_new` của `speak_translated_faster.py`; chặn log URL của script cũ.
- Sonify dùng translator thực tế, xóa cache RAM trước từng lượt. Cả hai tạo
  session mới cho mỗi tác vụ; cache phía Google không kiểm soát được.
- Đảo thứ tự chạy ở lượt chẵn; không có lượt làm nóng riêng. Dùng trung vị để
  hạn chế ảnh hưởng những lượt mạng chậm. Min/max nằm trong file JSON.
- TTS dùng cùng bản dịch Sonify đầu tiên thành công cho cả hai engine; script
  cũ bỏ CR/LF như đường xử lý thực tế. Cột trước sửa gọi binary `fast-tts` với
  văn bản giữ nguyên đoạn. Cột sau sửa gọi `tts.synthesize` hiện tại của Sonify.
- TTS tính cả khởi động binary, tải toàn bộ âm thanh và tạo/đọc MP3; không phát
  âm thanh, không tăng tốc MP3. Engine mới dùng release binary và 4 jobs mặc định.
- Không tính lấy vùng chọn, khởi động CLI, IPC daemon, thông báo hoặc thời gian
  khởi động/phát âm thanh. Vì vậy không phải phép đo độ trễ toàn bộ phím tắt.
- Mẫu tổng hợp nhỏ, có câu lặp lại; kết quả phụ thuộc mạng và cache dịch vụ,
  chưa đủ để suy rộng sang mọi văn bản hoặc chênh lệch vài chục mili giây.

Một phép đo phụ với đầu ra âm thanh giả, phát 0,05 giây và lấy trung vị 3 lượt,
cho thời gian chạy `ffplay` khoảng 0,20 giây và `mpv` khoảng 0,15 giây. Sonify
hiện ưu tiên `mpv`, dự phòng `ffplay`. Phép đo này không phản ánh độ trễ tới tai
người dùng trên thiết bị âm thanh thật.

## Chạy lại

```bash
uv run python tools/benchmark_legacy.py --rounds 5 \
  --legacy-root /data/IMPORTANT/My-utilities \
  --fast-tts-bin ../fast_tts/target/release/fast-tts \
  --include-preserved-fast-tts --output docs/benchmarks/benchmark-results-current.json
```

Script: `tools/benchmark_legacy.py`. Dữ liệu từng lượt: `benchmark-results.json`.
Mã thay đổi đã qua 60 tests, Ruff lint, kiểm tra kiểu bằng ty, compileall và kiểm
tra định dạng các file Python được sửa. Kiểm tra định dạng toàn repo vẫn phát
hiện hai file có định dạng cũ (`background.py`, `notification.py`), không sửa
trong tác vụ này.

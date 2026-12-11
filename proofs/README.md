# Chứng minh Lean 4 cho Sonify

Mô hình và chứng minh cho hai phần logic của Sonify. Không dùng Mathlib; kiểm
tra với Lean 4.36.0.

```bash
cd proofs && lake build && cd ..
uv run python proofs/conform.py   # so mô hình với code Python
```

## Đã chứng minh

`Sonify/Chunking.lean` (thuật toán của `_split_chunks`), đúng với mọi quy tắc
chọn điểm cắt:

| Định lý | Nội dung |
|---|---|
| `split_lossless` | Ghép các đoạn và dấu phân cách được đúng văn bản đầu vào |
| `split_fits` | Mỗi đoạn không vượt giới hạn byte |
| `split_succeeds_of` | Luôn chia được nếu lúc nào cũng còn điểm cắt vừa giới hạn |
| `split_rejects_uncuttable` | Không có điểm cắt mà quá giới hạn thì bị từ chối |

`Sonify/Python.lean` (quy tắc cụ thể trong `core/translator.py`):

| Định lý | Nội dung |
|---|---|
| `py_split_words` | Không có từ nào quá giới hạn thì luôn chia được |
| `py_split_cjk` | Văn bản viết liền, mỗi cụm kết thúc bằng dấu CJK và vừa giới hạn, luôn chia được |
| `py_split_rejects` | Đoạn dài không có khoảng trắng lẫn dấu CJK bị từ chối |
| `py_rejoin_id` | Ghép lại các đoạn chưa dịch được đúng đầu vào: không chèn thừa dấu cách |

`Sonify/Orchestration.lean` (`Orchestrator`), với mọi thứ tự sự kiện:

| Định lý | Nội dung |
|---|---|
| `reachable_ok` | Không bao giờ gặp `Invalid transition`; bất biến `Inv` luôn đúng |
| `idle_iff_no_workers` | `IDLE` khi và chỉ khi không còn worker |
| `cancelled_cannot_advance` | Tác vụ đã hủy không đổi được trạng thái |

`Inv` gồm: tối đa 4 worker; chỉ tác vụ hiện tại là chưa bị hủy; trạng thái khớp
với bước mà tác vụ hiện tại đang chạy.

## Giả định và phạm vi

- Mô hình được viết tay. `conform.py` so nó với code Python trên đầu vào ngẫu
  nhiên: đây là kiểm thử, không phải chứng minh.
- Mỗi khối `with self.lock` được coi là một bước nguyên tử.
- Chưa mô hình hóa: khóa Piper, tiến trình trình phát và việc dọn dẹp nó,
  `on_error`/`last_error`, IPC, cache, `SessionPool`, dịch vụ dịch và TTS.
- Không có định lý về tiến độ: nếu một worker bị treo, chứng minh không nói rằng
  nó sẽ kết thúc.

## Hạn chế còn lại

Một đoạn dài hơn giới hạn mà không có khoảng trắng và không có dấu
`。！？｡，、；､` vẫn bị từ chối. Giới hạn là 4500 byte, và 450 byte khi phải dùng
MyMemory dự phòng.

# Sprite Studio

Công cụ tạo animation sprite cho game từ một ảnh nhân vật hoặc vật phẩm, chạy trên ComfyUI ở máy bạn (hoặc Google Colab).
Gồm ba trang:

- **Tạo animation** (`/animate`): tạo **nhân vật** hoặc **vật phẩm** (kiếm, trượng, khiên, rương, đồng xu...) từ một ảnh;
  chọn hành động, góc nhìn, số bản, **vật phẩm cầm trên tay** kèm **kiểu cầm** (một tay / hai tay / tay phải / tay trái),
  hỗ trợ **dịch tự động & thủ công mô tả sang tiếng Anh**;
  công cụ xếp hàng chạy trên ComfyUI, hiện xem trước, cho chọn bản đẹp nhất (tách riêng theo từng bộ vật phẩm cầm)
  và xuất **Godot SpriteFrames (.tres)**, **Unity (.png + .png.meta cắt sẵn)**, **Atlas gộp (Aseprite JSON)** hoặc gói chung (từng frame PNG, sprite sheet + JSON, GIF).
  Trước khi tạo animation, công cụ vẽ lại nhân vật đúng góc nhìn và dáng đứng tự nhiên (bỏ T-pose, ghép vật phẩm vào tay) bằng FLUX.2 klein;
  có thể xem trước và vẽ lại tư thế này. Có nút **Sửa / Đổi tên**, **Nhân bản**, **Xoá** và **Thùng rác** để khôi phục 1 chạm.
- **Xem tổng hợp** (`/viewer`): xem từng animation to (tự căn tâm với vật phẩm, căn chạm đất với nhân vật), đổi nhanh trang bị cầm tay,
  **chỉnh nhanh FPS & bỏ frame lỗi/trùng** (lưu đè hoặc khôi phục gốc), tua frame, bóng frame trước, đường chân;
  chế độ **Chuỗi** hỗ trợ **kéo thả sắp xếp thứ tự** phát nối các animation; **Sân thử** điều khiển nhân vật bằng phím
  (←/→ đi, Shift chạy, W nhảy, J tấn công, K phép, H bị đánh, L gục).
- **Model 3D** (`/model3d`): dựng model 3D (.glb có màu) từ ảnh nhân vật hoặc vật phẩm bằng Pixal3D / TRELLIS.2
  có sẵn trong ComfyUI, để sau này gắn xương và đổi vũ khí trong game 3D (Godot). Nhân vật nên để AI vẽ lại dáng chữ T,
  nhìn thẳng, tay không (có thể thêm mặt bên, mặt sau do AI vẽ); màu texture tự chỉnh theo ảnh gốc;
  vũ khí dựng thành model riêng. Mức chất lượng mở theo VRAM: từ 8 GB (nhẹ cho game),
  11 GB (vừa), 16 GB (chi tiết, ví dụ trên Colab). Cần chọn nhóm "Model 3D" ở trang Thiết lập để tải mô hình.
- **Thiết lập** (`/`): kiểm tra máy, báo thiếu, cài bổ sung.

## Animation được lưu ở đâu?

- **Trên máy cá nhân:** nằm trong thư mục dự án tại `data/library/<tên_nhân_vật>/`:
  - `source.png` & `character.json`: ảnh gốc và thông tin nhân vật/vật phẩm.
  - `poses/`: các ảnh tư thế bắt đầu (theo góc nhìn, vật phẩm cầm và kiểu cầm).
  - `results/<mã_job>/`: kết quả từng lượt tạo đã hậu kỳ (`sheet.png`, `sheet.json`, `preview.gif`, `f00.png`…).
  - `data/trash/`: thùng rác lưu tạm nhân vật/vật phẩm đã xoá kèm danh sách animation để khôi phục khi cần.
  - `<ComfyUI>/output/sprite_studio/<tên_nhân_vật>/`: bản xuất thô ban đầu từ ComfyUI.
- **Trên Google Colab:** thư mục `data` được nối thẳng tới **`MyDrive/SpriteStudio/data/library/<tên_nhân_vật>/results/`** trên Google Drive của bạn.

## Chạy

Windows: bấm đúp `run.bat`. Lần đầu nó tự tạo môi trường Python và cài thư viện, sau đó mở
http://127.0.0.1:7860 trong trình duyệt. Cần Python 3.11 trở lên.

Cập nhật bản mới từ GitHub: đóng cửa sổ `run.bat`, bấm đúp `update.bat`, rồi mở lại `run.bat`.

Người khác trong mạng LAN vào bằng `http://<IP máy bạn>:7860`. Các nút cài đặt chỉ bấm được trên chính máy chạy công cụ.

## Chạy trên Google Colab (song song với bản trên máy)

Dùng khi máy yếu, đang tắt, hoặc muốn GPU mạnh hơn. Cần Colab có compute unit trả phí (Pro/Pro+, hoặc Google AI Pro/Ultra)
và GPU L4 hoặc A100.

1. Mở notebook: https://colab.research.google.com/github/trluc-tieu/sprite-studio/blob/main/notebooks/SpriteStudio_Colab.ipynb
   (repo private: lần đầu Colab sẽ xin quyền đọc GitHub; hoặc tải file `notebooks/SpriteStudio_Colab.ipynb` rồi File → Upload notebook).
2. Làm theo phần "Cần chuẩn bị" ở đầu notebook (chọn GPU, thêm secret `GITHUB_TOKEN`).
3. Runtime → Run all, rồi bấm link ở ô cuối để mở Sprite Studio.

Mô hình, nhân vật và kết quả lưu ở `MyDrive/SpriteStudio` trên Google Drive, nên chỉ tải mô hình một lần.
Thư viện trên Colab tách riêng với thư viện trên máy; muốn đem kết quả về thì tải zip hoặc xuất Godot như bình thường.

Lệnh dùng trình thiết lập không cần giao diện: `python -m app.cli scan` và `python -m app.cli install --yes`.

## Trình thiết lập làm gì

1. Tìm ComfyUI: đọc cấu hình đã lưu, cấu hình của ComfyUI Desktop, các thư mục thường gặp. Không thấy thì cho nhập đường dẫn.
2. Đọc GPU/VRAM (nvidia-smi), RAM, dung lượng ổ trống và chọn cấu hình phù hợp
   (ví dụ 12 GB VRAM dùng Wan 2.2 14B GGUF Q4_K_M; RAM dưới 48 GB dùng text encoder fp8).
3. So với `app/setup/manifest.yaml`: custom node nào chưa có, mô hình nào chưa có (tìm cả trong `unet`/`diffusion_models`,
   `text_encoders`/`clip`, và các thư mục khai báo trong `extra_model_paths.yaml`).
4. Nếu ComfyUI đang chạy (cổng 8000 của Desktop hoặc 8188), hỏi `/object_info` để biết node đã nạp được chưa.
5. Bấm **Cài bổ sung**: clone node (git, hoặc tải zip nếu máy không có git), cài requirements bằng Python của ComfyUI
   nhưng giữ nguyên torch, chép workflow SpriteKiln, tải mô hình từ Hugging Face (tải tiếp khi bị ngắt, kiểm tra SHA256 nếu có).

Không xoá hay ghi đè mô hình có sẵn. Mô hình cần token Hugging Face thì đặt biến môi trường `HF_TOKEN` trước khi chạy.

## Mức phần cứng

| VRAM (GPU NVIDIA) | Mức | Ghi chú |
|---|---|---|
| từ 22 GB | Đầy đủ, chất lượng cao | Wan 14B Q8 |
| 11 đến 22 GB | Đầy đủ | Wan 14B Q4_K_M |
| 8 đến 11 GB | Nhẹ, thử nghiệm | Wan 14B Q3_K_M, nên dùng video ngắn |
| 6 đến 8 GB | Chỉ ảnh tĩnh | Tắt animation, không tải Wan |
| dưới 6 GB, không có GPU NVIDIA, RAM dưới 15 GB, hoặc ổ không đủ chỗ | Không hỗ trợ | Khoá nút cài; dùng Sprite Studio của máy mạnh qua LAN |

Ngưỡng nằm trong `profiles` của manifest. Các mức "thử nghiệm" cần chạy thử trên máy thật để chốt.

## Đổi mô hình hay thêm tính năng

Sửa `app/setup/manifest.yaml`. Lần mở sau, mọi máy sẽ thấy phần còn thiếu và được nhắc cài.

## Phát triển

```
python -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest -q tests
```

Mã nguồn node và workflow SpriteKiln (GPL-3.0) được tải về lúc cài, không nằm trong thư mục này.

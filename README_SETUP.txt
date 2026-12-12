============================================================
  RegMuse - Huong dan cai dat tren may moi & Tu cap nhat
============================================================

1. YEU CAU TREN MAY MOI (Windows 10/11):
   - Cai Python 3.10 tro len (khi cai nho tick "Add Python to PATH").
   - Khong can cai Node.js (giao dien web da duoc dong goi san).

2. CHAY 1 CHAM:
   - Giai nen thu muc RegMuse ra mot noi co dinh (vi du D:\RegMuse).
   - Nhan dup vao file:  Cai_dat_va_Chay.bat
   - Lan dau tool tu tao .venv, cai thu vien trong requirements.txt
     va tu mo trinh duyet tai http://127.0.0.1:8766

3. CHAY DANG WEB / MAY AO / VPS (truy cap tu may khac):
   - Tren may chay tool (hoac VPS), chay lenh:
     .venv\Scripts\python.exe start_webui.py --host 0.0.0.0 --port 8766 --supervisor
   - Tu may khac mo trinh duyet vao: http://<IP-MAY-CHAY-TOOL>:8766

4. CO CHE TU CAP NHAT (AUTO-UPDATE):
   - Khi ban day code len GitHub (Public hoac Private):
   - Mo WebUI -> bam nut phien ban / "Cap nhat" o thanh tren cung.
   - Nhap link GitHub Repo (vi du https://github.com/tenban/RegMuse) va nhanh (main).
     (Neu repo Private thi dien them GitHub Personal Access Token).
   - Bam "Kiem tra ban moi" -> "Cap nhat ngay".
   - Toan bo du lieu Kho Muse (webui.db), mail, ma moi va log duoc giu nguyen 100%.

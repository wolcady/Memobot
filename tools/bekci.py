"""Bekçi başlatıcısı (çok küçük; güncellemede değişmesi gerekmez): tools/supervisor.py'yi çalıştırır, o 76 ile
çıkarsa (kendi kodu güncellendi) yeni koduyla yeniden başlatır.  MEMOBOT_BEKCI.bat bunu çağırır."""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    while True:
        p = subprocess.Popen([sys.executable, "-m", "tools.supervisor"], cwd=ROOT)
        while True:
            try:
                rc = p.wait()
                break
            except KeyboardInterrupt:          # Ctrl+C bekçiye ve bota da gider: onların temiz kapanmasını bekle
                continue
        if rc != 76:
            return rc


if __name__ == "__main__":
    sys.exit(main())

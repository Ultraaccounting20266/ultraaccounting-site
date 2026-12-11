# UltraAccounting Print Helper 1.4 — customer PC par install

1. `UltraPrintHelper-Setup.exe` chalayein (admin ki zaroorat nahi). Windows
   "protected your PC" dikhaye to More info > Run anyway.
2. "Start Print Helper automatically when Windows starts" tick rehne dein.
   Helper ghadi ke paas tray me printer icon ke saath chalta rahega, aur har
   baar Windows on hone par khud start hoga.
3. Printer Windows me ek baar install hona chahiye (Epson PLQ-20/PLQ-30 driver,
   ya Olivetti PR2). Settings > Printers me naam dikhna chahiye.
4. Passbook page > Settings > Direct USB Print > **Connect helper**. UltraAccounting
   site ke liye koi Yes box nahi aata. Koi aur website ho to ek hi baar Yes poochha
   jaata hai, phir yaad rehta hai.
5. **Refresh** > printer chunein (passbook printer list me sabse upar aata hai).
6. Profile: **Olivetti PR2 (Bank mode, PLQ-20)** — PLQ-20/PLQ-30 PR2 mode ke liye.
7. **Test Print**.

Helper dobara khol diya to doosri copy khud band ho jaati hai ("already
running"). Tray menu: Show printers, Open Passbook page, Open log folder, Forget
remembered websites, Start with Windows, Exit.

Check: browser me http://127.0.0.1:8765/status kholein, `"version": "1.4.0"` aana chahiye.

Files: `%APPDATA%\UltraPrintHelper\` (log.txt, token.txt, config.json).

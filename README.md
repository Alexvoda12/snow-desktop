# ❄ Snow Desktop

Снегопад на рабочем столе Linux. Прозрачный слой, при этом **клики и
скролл проходят насквозь** — снег не перехватывает ввод.

Работает в двух режимах:

- **Wayland + wlr-layer-shell** — Hyprland, Sway, river, labwc, Wayfire и
  другие композиторы с этим протоколом;
- **X11** — любой EWMH-совместимый оконный менеджер (Openbox, i3, bspwm,
  XFCE, MATE, Cinnamon, KDE X11 и т.д.) при включённом композиторе
  (picom/compton или штатный композитор DE).

Если Wayland-композитор не поддерживает layer-shell (GNOME/Mutter и
композиторы без этого протокола), включается запасной вариант —
полноэкранное прозрачное окно. Он работает, но может закрывать панель и не
умеет слой «На обоях».

## Где что поддерживается

| Сессия | Отрисовка | Поверх окон | На обоях | Пауза fullscreen |
|---|---|---|---|---|
| Hyprland / Sway / river / labwc / Wayfire / KDE Plasma | layer-shell | да | да | Hyprland, Sway |
| X11 + композитор | DOCK/DESKTOP-окно | да | да | через EWMH + DPMS |
| GNOME/Mutter и др. без layer-shell | полноэкранное окно | да* | нет | нет |

> [!WARNING]
> **Ограничения**
>
> «Абсолютно любой» WM средствами обычного приложения сделать нельзя:
> GNOME/Mutter не поддерживает layer-shell. Там включается полноэкранный
> fallback — он работает, но может закрывать панель, не умеет слой «На
> обоях», а для иконки в трее нужно расширение AppIndicator. На X11
> обязателен композитор для прозрачности.

## Скриншоты

Снято в Hyprland + Quickshell, монитор 2560×1440.

**8 рабочий стол · Шторм · 500 снежинок · поверх окон**

![Шторм на 8 рабочем столе](screenshots/01-workspace-8-storm.png)

**Метель · 1200 снежинок**

![Метель на 8 рабочем столе](screenshots/02-workspace-8-blizzard.png)

**Слой «На обоях» · снег уходит за окно**

![Слой «На обоях»](screenshots/03-workspace-8-wallpaper.png)

**Настройки в трее**

<table>
  <tr>
    <td align="center"><img src="screenshots/04-settings-main.png" width="210" alt="Главное меню"><br><sub>Главное меню</sub></td>
    <td align="center"><img src="screenshots/05-settings-intensity.png" width="210" alt="Интенсивность"><br><sub>Интенсивность</sub></td>
    <td align="center"><img src="screenshots/06-settings-amount.png" width="210" alt="Количество снежинок"><br><sub>Количество снежинок</sub></td>
    <td align="center"><img src="screenshots/07-settings-layer.png" width="210" alt="Слой"><br><sub>Слой</sub></td>
  </tr>
</table>

## Видео

https://github.com/user-attachments/assets/a768cf33-1917-47e3-9a95-258d0a278ecb

[Скачать MP4](media/snow-desktop-demo.mp4)

## Трей

В трее висит снежинка. Меню:

- **Снег включён** — галочка, включает/выключает снегопад;
- **Интенсивность** — Тихий / Обычный / Сильный / Шторм (ветер + скорость
  падения);
- **Количество снежинок** — Авто / Мало (150) / Средне (300) / Много (500) /
  Очень много (800) / Метель (1200) на монитор;
- **Слой** — Поверх окон / На обоях (за окнами);
- **Перезапустить снег**, **Выход**.

Настройки сохраняются в `~/.config/snow-desktop/state.json` и переживают
перезагрузку. При изменении интенсивности/количества/слоя процесс снега
перезапускается за доли секунды.

Трей использует StatusNotifierItem (Quickshell, Waybar, KDE, XFCE и др.).
Если на X11 SNI-хоста нет, автоматически включается классическая XEmbed-
иконка (`Gtk.StatusIcon`). На GNOME без расширения AppIndicator трея не
будет — снег всё равно запустится, управлять можно через `snow-toggle` или
`state.json`.

Если иконки не видно в Quickshell — она может быть в overflow-меню трея;
закрепи (Pin) её там.

## Запуск вручную

```bash
cd ~/snow-desktop
python3 snow.py                 # просто снег
python3 snow-tray.py            # трей (сам поднимет снег)
```

Переключатель без трея (запускает в фоне, пишет лог в `snow.log`):

```bash
./snow-toggle                   # включить / выключить
./snow-toggle --layer bottom --wind 0.4
```

Остановить: `./snow-toggle` ещё раз, либо `pkill -f 'python3 .*snow\.py'`,
либо `Ctrl+C` в терминале, где запущен `snow.py`. Трей синхронизируется с
внешним запуском/остановкой.

## Автозапуск

Сейчас включён systemd-сервис (Hyprland):

```bash
systemctl --user status snow-tray.service
```

Сервис лежит в `~/.config/systemd/user/snow-tray.service`, привязан к
`graphical-session.target` и стартует при входе в сессию.

Управление:

```bash
systemctl --user restart snow-tray.service   # перезапустить трей и снег
systemctl --user disable --now snow-tray.service
systemctl --user enable --now snow-tray.service
```

В оконных менеджерах, которые не активируют `graphical-session.target`
(Openbox, i3, bspwm и т.п.), используй XDG autostart:

```bash
mkdir -p ~/.config/autostart
cp ~/snow-desktop/snow-tray.desktop ~/.config/autostart/
```

Файл `snow-tray.desktop` уже лежит рядом. Если проект в другом месте —
поправь в нём путь `Exec=`. Запускать одновременно systemd-сервис и XDG
autostart можно: второй экземпляр трея сам выйдет по lock-файлу.

Альтернатива без трея — строка в конфиге WM. Для Hyprland:

```ini
exec-once = python3 /home/alex/snow-desktop/snow.py --layer overlay
```

Горячая клавиша-переключатель (пример для Hyprland):

```ini
bind = SUPER, F10, exec, /home/alex/snow-desktop/snow-toggle
```

### Меню приложений

Чтобы запускать снег как обычное приложение, установи ярлык и иконку:

```bash
mkdir -p ~/.local/share/applications \
         ~/.local/share/icons/hicolor/256x256/apps
cp ~/snow-desktop/snow.desktop ~/.local/share/applications/
cp ~/snow-desktop/icon.png \
   ~/.local/share/icons/hicolor/256x256/apps/snow-desktop.png
update-desktop-database ~/.local/share/applications 2>/dev/null || true
gtk-update-icon-cache -f -t ~/.local/share/icons/hicolor 2>/dev/null || true
```

В меню появится **«Снег»**. Запуск через неё включает снегопад (даже если
он был выключен в трее) и перезапускает сервис, если он уже работает.

## Опции `snow.py`

| Опция | По умолчанию | Что делает |
|---|---|---|
| `--layer overlay\|top\|bottom` | `overlay` | `overlay` — поверх всех окон; `top` — поверх обычных окон, но в слое топ-баров; `bottom` — на обоях, **за** окнами. На X11 `top` = `overlay`, `bottom` = DESKTOP-окно |
| `--backend auto\|layer\|x11\|window` | `auto` | `auto` — layer-shell на Wayland, X11 на X11, полноэкранное окно как fallback; можно принудительно выбрать |
| `--flakes N` | авто (`площадь / 10 000`) | количество снежинок на монитор; `0` — авто |
| `--wind F` | `1.0` | сила ветра; `0` — штиль, минус — в другую сторону |
| `--speed F` | `1.0` | множитель скорости падения (0.2–4.0) |
| `--fps N` | `60` | кадров в секунду (10–144); `30` заметно экономит батарею |
| `--seed N` | `20261203` | зерно генератора — другой рисунок снега |
| `--no-pause-fullscreen` | выкл. | не прятать снег поверх fullscreen-видео/игр |

Примеры:

```bash
python3 snow.py --layer bottom          # снег на обоях, окна его закрывают
python3 snow.py --wind 0 --flakes 600   # густой спокойный снегопад
python3 snow.py --fps 30                # тише для ноутбука
python3 snow.py --backend x11           # принудительно X11 (XWayland)
```

## Зависимости

Обязательные:

```bash
sudo pacman -S python-gobject gtk3 python-cairo
```

Для Wayland layer-shell:

```bash
sudo pacman -S gtk-layer-shell
```

Для трея:

```bash
sudo pacman -S python-pillow libayatana-appindicator
```

Для X11-прозрачности и паузы fullscreen:

```bash
sudo pacman -S picom python-xlib xorg-xprop xorg-xset
```

`gtk-layer-shell`, `libayatana-appindicator`, `python-pillow`, `python-xlib`
необязательны: без них снег работает, но соответствующие функции отключаются
или используется запасной путь.

Проверка Wayland-слоя:

```bash
python3 -c "import gi; gi.require_version('GtkLayerShell','0.1'); from gi.repository import GtkLayerShell; print('ok')"
```

## Как это устроено

- На Wayland с layer-shell создаётся по одному прозрачному слою на каждый
  монитор. На X11 — DOCK-окно (поверх) или DESKTOP-окно (на обоях) с
  геометрией монитора. Без layer-shell — полноэкранное окно.
- Снежинки — заранее отрендеренные Cairo-спрайты (мягкие боке и
  шестилучевые кристаллы) с параллаксом по глубине, покачиванием и
  порывами ветра. Поэтому несколько сотен штук недорого стоят.
- Пустой input region делает окно полностью «сквозным» для мыши; на
  Wayland дополнительно вызывается `set_pass_through(True)`.
- Раз в 2 секунды проверяется fullscreen/DPMS: на Hyprland через
  `hyprctl`, на Sway через `swaymsg`, на X11 через EWMH (`_NET_ACTIVE_WINDOW`
  + `_NET_WM_STATE_FULLSCREEN`) и `xset q`. На прочих Wayland-композиторах
  пауза отключена.
- При подключении/отключении монитора слои пересоздаются автоматически.
- Трей — StatusNotifierItem через `AyatanaAppIndicator3`, с XEmbed-fallback
  на X11. Второй экземпляр трея не запускается (lock-файл).

## Удалить

```bash
systemctl --user disable --now snow-tray.service 2>/dev/null
pkill -f 'python3 .*snow\.py' 2>/dev/null
rm -rf ~/snow-desktop ~/.config/systemd/user/snow-tray.service \
    ~/.config/snow-desktop ~/.cache/snow-desktop
rm -f ~/.local/share/applications/snow.desktop \
    ~/.config/autostart/snow-tray.desktop
```

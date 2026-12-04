# claude-manager (`cm`)

[English](README.md) | **Українська**

## Швидке встановлення

```bash
curl -fsSL https://raw.githubusercontent.com/Alexshl/claude-manager/main/quick-install.sh | bash
```

Інтерактивний інсталятор перевіряє залежності, ставить їх (з підтвердженням) і викликає `install.sh`.

Запускає й підтримує живими сесії Claude Code з Remote Control всередині tmux на домашній машині, щоб вони з'являлись у Claude Desktop на іншому комп'ютері. Мережевих серверів немає.

Канал керування — постійна «control»-сесія (`claude --remote-control "<host>-manager"`), що працює в `control/` цього репозиторію. Її `CLAUDE.md` вчить її користуватись `cm`.

## Вимоги

Python 3.10+ (лише stdlib), tmux, Claude Code (`claude` у PATH). macOS або Linux.

## Встановлення

```bash
./install.sh
claude   # один раз інтерактивно — залогінитись
```

Скрипт створює venv (`~/.local/share/claude-manager/venv`), лінкує `cm` у `~/.local/bin`, ставить launchd-агент (macOS) або systemd user unit (Linux, + `loginctl enable-linger`) із запуском `cm daemon`, і реєструє control-сесію. Повторний запуск безпечний.

Видалення: `./uninstall.sh` (`--purge` — ще й стан та логи).

## Команди

| Команда | Опис |
|---|---|
| `cm sessions [--dir X] [--limit N] [--json]` | збережені сесії Claude (`~/.claude/projects`) |
| `cm ls [--json]` | керовані сесії: ім'я, id, каталог, alive/dead, перезапуски |
| `cm start <dir> [--name N] [--mode M] [--create] [--clone URL]` | нова сесія; `--create` — `mkdir -p`; `--clone` — клонувати, якщо каталогу нема (`owner/repo` через `gh repo clone`, інакше `git clone`) |
| `cm resume <id\|префікс> [--name N] [--mode M] [--fork\|--force]` | взяти під керування збережену сесію (див. «Конфлікти») |
| `cm stop <id\|ім'я>` | зупинити й прибрати зі стану |
| `cm restart <id\|ім'я>` | перезапустити |
| `cm logs <id\|ім'я> [-n N]` | останній вивід терміналу |
| `cm send <id\|префікс\|ім'я> <текст\|-> [--wait N]` | надіслати повідомлення в живу керовану сесію одним bracketed paste + Enter (`-` — читати stdin; до 16000 символів; керівні символи відхиляються; сесія `manager` — ніколи). Коди виходу: 0 надіслано, 1 інша помилка (також `manager`, неоднозначний id, поганий текст), 3 не керована або мертва, 4 діалог/запит дозволу на екрані або нема свого процесу claude у її вікні; перед текстом, що починається з `-`, ставте `--` (`--wait N` чекає до N с, поки зникне діалог) |
| `cm answer <id\|префікс\|ім'я> (--option N \| --text -) [--expect-label L]` | відповісти на віджет AskUserQuestion (одне питання, одиночний вибір) у живій керованій сесії: стрілками до пункту N (або до «Type something.» для `--text -`, один рядок зі stdin), курсор і введений текст перевіряються перед Enter, після нього віджет має закритися. Запити дозволів, стартові діалоги, віджети з кількома питаннями / multiselect і `--expect-label`, що не збігся (лейбл пункту N має починатися з L), дають код 4 без жодного натискання; 1 — погані аргументи, N поза діапазоном, багаторядковий текст, курсор/текст не підтвердились; 5 — Enter надіслано, але віджет не закрився (відповідь могла пройти); 3 — не керована або мертва. `cm send` як і раніше відмовляє на будь-якому віджеті |
| `cm who <id\|префікс\|ім'я> [--json]` | JSON: `session_id`, `managed`, `alive`, `holders` (`pid`, `remote_control`, `ours`). `cm ls --json` також містить `session_id`, `window`, `control` |
| `cm progress <0-100> [етап] [--waiting W] [--session ID] [--clear]` | записати прогрес сесії, що викликає, у `~/.cache/claude-progress/<session_id>.json` (`pct`, `stage`, `waiting`, `updated`). Сесія визначається за процесом `claude` над командою (її id у cm) або `CLAUDE_CODE_SESSION_ID`; `--session` вказує явно, `--clear` видаляє файл |
| `cm daemon [--once] [--interval 30]` | цикл підтримки |
| `cm update` | `git pull --ff-only`, `pip install -e` якщо змінився pyproject, перезапуск сервісу демона (tmux-сесії живуть) |
| `cm control` | зареєструвати control-сесію |

Режими `--mode`: acceptEdits, auto, bypassPermissions, default, dontAsk, plan. За замовчуванням для всіх сесій (включно з control) — `auto`.

## Конфіг

`~/.config/claude-manager/config.json`:
- `default_permission_mode` — режим за замовчуванням (`auto`);
- `host_label` — назва хоста в імені сесії (інакше коротка назва хоста);
- `control_id` — фіксований id control-сесії (генерується сам).

Ім'я сесії в Claude Desktop: `<host>: <name>`, напр. `macmini: fdesk`; control — `macmini: manager`.

## Прогрес у назві сесії

Remote Control показує тільки назву сесії, без статуслайну. Сесія повідомляє прогрес командою `cm progress 45 "етап"`; приблизно раз на хвилину демон читає файли прогресу керованих сесій і, коли відсоток змінився, вписує у вікно сесії `/rename [45%] <host>: <name>` (працює й коли сесія зайнята). Він чекає, поки на екрані діалог дозволу, стартовий діалог чи віджет питання або в рядку вводу є текст, повторює назву після перезапуску, один раз повертає звичайну назву після `cm progress --clear` і ніколи не чіпає сесію `manager`. У `state.json` cm зберігає назву без префікса.

## Конфлікти при resume

Перед `cm resume` скануються процеси (`ps -axo pid,ppid,args`) на uuid сесії. Якщо її тримає чужий `claude` (поза нашим tmux) — відмова з поясненням. `--fork` запускає `claude --resume <id> --fork-session --session-id <новий>` і зберігає новий id. `--force` завершує чужий процес (SIGTERM, через 5 с SIGKILL), але лише якщо він без `remote-control`; remote-control процес не чіпається навіть з `--force`.

## Перезавантаження

Демон стартує разом із системою й піднімає всі бажані сесії через `--resume` (перший запуск не рахується в `restarts`). Сервіс налаштований так (`AbandonProcessGroup` / `KillMode=process`), що перезапуск демона (`cm update`) не вбиває tmux.

## Як це працює

- Бажаний стан: `~/.config/claude-manager/state.json` (з урахуванням `XDG_CONFIG_HOME`), запис атомарний, з файловим локом.
- tmux-сесія `cm`, по вікну на сесію (ім'я — перші 8 символів id).
- Нова сесія: `claude --session-id <uuid> --remote-control "<host>: <name>" --permission-mode auto`; якщо jsonl з таким id вже існує — `--resume <uuid>`.
- Демон перезапускає мертві сесії з експоненційним backoff (до 10 хв; скидається після 10 хв стабільної роботи). Лог: `~/.local/state/claude-manager/daemon.log`.
- Перед запуском каталог позначається довіреним у `~/.claude.json` (`projects[<path>].hasTrustDialogAccepted`); одноразова копія — `~/.claude.json.cm-bak`.

## Тести

```bash
python3 -m unittest discover -s tests -t .
```

## Безпека

Сесії працюють без нагляду в режимі `auto`. Змініть `default_permission_mode` у config.json, якщо це неприйнятно.

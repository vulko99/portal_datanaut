# DataNaut – инсталиране и поддръжка (PythonAnywhere)

Пътищата по-долу са за потребител `vulko99`. Командите се пускат в **Bash конзола** на PythonAnywhere.

## 1. Обновяване след всяка промяна в кода

```bash
cd ~/portal_datanaut
git pull
/home/vulko99/.virtualenvs/portal_portal/bin/pip install -r requirements.txt
/home/vulko99/.virtualenvs/portal_portal/bin/python manage.py migrate
/home/vulko99/.virtualenvs/portal_portal/bin/python manage.py collectstatic --noinput
```

После: таб **Web** → **Reload**.

## 2. Настройки във файл `.env` (еднократно)

Всички пароли и ключове стоят във файл `~/portal_datanaut/.env`. Той не се качва в git. Чете се и от сайта, и от автоматичните задачи.

```bash
cd ~/portal_datanaut
cp .env.example .env
nano .env
```

Попълни `DJANGO_SECRET_KEY` (същия като в WSGI файла) и имейл настройките. Запиши с `Ctrl+O`, `Enter`, `Ctrl+X`. После **Reload**.

## 3. Автоматични задачи (еднократно)

Таб **Tasks** → **Scheduled tasks** → час, например 06:00 → команда:

```
cd /home/vulko99/portal_datanaut && /home/vulko99/.virtualenvs/portal_portal/bin/python manage.py send_renewal_reminders && /home/vulko99/.virtualenvs/portal_portal/bin/python manage.py backup_data
```

Всеки ден тази задача прави две неща:
- праща имейл на собственика на договор 90, 60, 30, 14 и 7 дни преди крайния срок за предизвестие и преди подновяването;
- прави бекъп в `~/portal_datanaut/backups/` и пази последните 14.

Условия:
- Имейлите тръгват само ако `EMAIL_HOST` е попълнен в `.env`.
- Всеки потребител трябва да има имейл в профила си (Admin → Users).

Проба без изпращане:

```bash
cd ~/portal_datanaut && /home/vulko99/.virtualenvs/portal_portal/bin/python manage.py send_renewal_reminders --dry-run
```

Веднъж седмично свали последния `backups/data-*.json.gz` на компютъра си (таб **Files**). Бекъп само на същия сървър не пази от загуба на сървъра.

## 4. Само HTTPS (еднократно)

Таб **Web** → **Force HTTPS** → Enabled → **Reload**.

## 5. Преминаване към PostgreSQL (когато дойде първият реален клиент)

1. Създай PostgreSQL база. Ако клиентите са банки, сървърът трябва да е в ЕС. При PythonAnywhere това е акаунт на eu.pythonanywhere.com плюс платената добавка Postgres. Може и друг доставчик с база във Франкфурт.
2. Добави в `.env` реда (с твоите данни):
   ```
   DATABASE_URL=postgres://ПОТРЕБИТЕЛ:ПАРОЛА@ХОСТ:ПОРТ/ИМЕ_НА_БАЗАТА
   ```
3. Пренеси всички данни (потребители, договори, фактури, история) с една команда:
   ```bash
   cd ~/portal_datanaut && /home/vulko99/.virtualenvs/portal_portal/bin/python manage.py copy_from_sqlite
   ```
   Командата сама проверява, че броят записи съвпада. Ако в PostgreSQL вече има данни, тя спира и нищо не презаписва.
4. **Reload**. Пази `db.sqlite3` още няколко седмици като резервно копие.

## 6. Курсове за EUR

Таблото показва всичко в EUR. Курсовете по подразбиране са в `datanaut_site/settings.py`. За да ги смениш без промяна в кода, добави в `.env`:

```
FX_RATES_TO_EUR=USD=0.86,GBP=1.15,CHF=1.07
FX_RATES_AS_OF=Dec 2026
```

## 7. Защита при вход

- След 5 грешни пароли за едно потребителско име входът спира за 15 минути. Важи и за портала, и за Admin.
- Сесията изтича след 8 часа и при затваряне на браузъра.

## 8. Файлове на договори и фактури

Качените файлове вече се отварят само през портала и само от собственика им. Ако в таб **Web** → **Static files** има ред за `/media/`, изтрий го и натисни **Reload**. Иначе файловете остават достъпни за всеки, който знае адреса.

## 9. Добавяне на потребители

Потребители се добавят от Users → **+ Add**. Това може само администратор: потребител с отметка *Staff* в Admin или член на групата `PortalAdmins`. Новият потребител получава имейл и сам си избира парола. На входната страница има и линк „Forgot password?“.

# DataNaut – инсталиране и поддръжка (PythonAnywhere)

Пътищата по-долу са за потребител `vulko99`. Командите се пускат в **Bash конзола** на PythonAnywhere.

## 0. Пускане на твоя компютър (VS Code, без PythonAnywhere)

**Еднократно:**
1. Инсталирай Python 3.12 от https://www.python.org/downloads/. На първия екран **сложи отметка „Add python.exe to PATH“**.
2. Във VS Code: `Ctrl+Shift+P` → **Git: Clone** → `vulko99/portal_datanaut` → избери папка → **Open**.

**Всеки път:**
- Във VS Code: **Terminal → New Terminal** и пиши `.\start_local.bat` (на Mac: `bash start_local.sh`).
- Може и с двоен клик на `start_local.bat` в папката.

Първия път отнема 1–2 минути. Скриптът прави среда, инсталира пакетите, създава базата и пита за потребителско име и парола на администратор. После сам отваря http://127.0.0.1:8000/en/portal/login/. За да спреш портала, затвори прозореца или натисни `Ctrl+C`.

Ако вече имаш папката с `db.sqlite3` от преди, в терминала пиши `git pull` и после `.\start_local.bat`. Старите данни остават. Влизат в организация „DataNaut Demo“, а твоят потребител става Administrator.

Локално `/admin/` не иска 2FA (настройка `ADMIN_REQUIRE_2FA=0` във файла `.env`). Входът с Microsoft локално не е нужен.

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

## 9. Клиенти (организации) и потребители

Всеки клиент е отделна **организация**. Служителите на един клиент виждат цялата работа на колегите си, от всички отдели. Друг клиент не вижда нищо от тях.

След `migrate` всички съществуващи данни отиват в организация **„DataNaut Demo“**. Superuser/Staff потребителите стават *Administrator*, всички останали стават *Editor*.

**Нов клиент:**
1. Отвори `/admin/` (само superuser има достъп) → **Organizations** → **Add** → въведи име → Save.
2. Отвори **Users** → **Add user**. Въведи име и парола → Save.
3. В секцията **DataNaut portal access** избери организацията и роля *Administrator* → Save.
4. Оттук нататък администраторът на клиента добавя колегите си сам от портала: Users → **+ Add**. Те получават имейл и сами си избират парола.

Ако си създаден като superuser с `createsuperuser`, дай си профил по същия начин (стъпка 3). Без профил порталът показва „No organization“.

**Роли:**

| Роля | Какво може |
|---|---|
| Administrator | Всичко + добавя и променя потребители и роли |
| Editor | Добавя и редактира договори, фактури, доставчици, импорт; одобрява заявки |
| Viewer | Само гледа всичко и тегли отчети |
| Requester | Само заявява достъп до услуги (Provisioning Hub) |

## 10. Адрес на портала: `app.datanauthq.com` (един за всички клиенти)

Всички клиенти влизат на **https://app.datanauthq.com**. Организацията се определя от акаунта при вход: всеки потребител вижда само данните на своята организация. Поддомейни за отделни клиенти няма (PythonAnywhere не поддържа wildcard поддомейни).

**В PythonAnywhere** (нужен е платен план за собствен домейн):
1. Web → **Add a new web app** → въведи `app.datanauthq.com` → **Manual configuration** → същата версия на Python като сегашния сайт.
2. **Virtualenv:** `/home/vulko99/.virtualenvs/portal_portal`.
3. **Static files:** URL `/static/` → `/home/vulko99/portal_datanaut/staticfiles`.
4. Отвори **WSGI configuration file** на новото web app и сложи същото съдържание като в WSGI файла на сегашния сайт: същият код, същата база.
5. Горе в таба Web има адрес от вида `webapp-XXXX.pythonanywhere.com`. В Cloudflare (DNS на `datanauthq.com`) добави запис **CNAME**: име `app`, стойност този адрес, **Proxy status: DNS only** (сиво облаче).
6. След като DNS заработи: Web → секция HTTPS → **Enable** с безплатен Let's Encrypt сертификат → **Force HTTPS** → **Reload**.
7. В `.env`: `SITE_URL=https://app.datanauthq.com` (линковете в имейлите и в публичния сайт водят тук).

## 11. Двуфакторна защита (2FA) и вход с Microsoft

**2FA с приложение на телефона** (Microsoft Authenticator, Google Authenticator и др.):
- Всеки потребител я включва сам: горе вдясно кликва името си → **Security** → сканира QR кода → въвежда кода.
- Получава 10 резервни кода (recovery codes) за случаите, когато телефонът не е под ръка.
- Администраторът на клиента може да я направи **задължителна** за всички в същата страница. Там може и да я нулира на колега, който е сменил телефона си.
- **/admin/ изисква 2FA.** След ъпдейта влез в портала → Security → включи я. Чак тогава `/admin/` ще те пусне. Входът в `/admin/` вече минава през входната страница на портала.

**Вход с Microsoft (еднократно, за DataNaut):**
1. Отвори https://portal.azure.com → **Microsoft Entra ID** → **App registrations** → **New registration**.
   - Name: `DataNaut`
   - Supported account types: **Accounts in any organizational directory (Multitenant)**
   - Redirect URI: **Web** → `https://app.datanauthq.com/accounts/microsoft/login/callback/`
2. Докато порталът е още и на `vulko99.pythonanywhere.com`: в **Authentication** добави и `https://vulko99.pythonanywhere.com/accounts/microsoft/login/callback/`.
3. **Certificates & secrets** → **New client secret** (24 месеца) → копирай **Value**. Запиши си датата на изтичане, преди нея трябва нов secret.
4. В `.env` на сървъра:
   ```
   MICROSOFT_CLIENT_ID=<Application (client) ID от Overview>
   MICROSOFT_CLIENT_SECRET=<Value от стъпка 3>
   ```
   После **Reload**. На входната страница се появява бутон „Sign in with Microsoft“.

**За всеки клиент:**
1. IT отделът на клиента ти дава своя **Tenant ID** (Entra ID → Overview).
2. Техен администратор одобрява приложението веднъж, като отвори:
   `https://login.microsoftonline.com/<TENANT_ID>/adminconsent?client_id=<MICROSOFT_CLIENT_ID>`
3. В `/admin/` → Organizations → клиентът → **Microsoft tenant ID** → Save.
4. По желание: отметка **Microsoft sign-in only**. Тогава входът с парола спира за хората на този клиент.

Потребителите трябва да са добавени в портала (Users → + Add) със **същия имейл като в Microsoft**. Порталът проверява и от коя фирма (tenant) идва входът. Служител на друга фирма не може да влезе, дори да има същия имейл. Входът с Microsoft се брои за двуфакторен, защото Microsoft прилага правилата на клиента.

## 12. Отчети за ползване от доставчиците (Licence usage)

Показва кои лицензи никой не ползва и колко струват на година в EUR. Сумата влиза в „Identified savings“ на таблото.

1. От админ панела на доставчика свали отчета за ползване като CSV или Excel. Пример: Bloomberg → BBA usage reports; LSEG Workspace → Admin → usage report.
2. Портал → **Licence usage** → **Upload usage report** → избери доставчика → качи файла.
   - Ако в отчета няма колона за продукт, избери услугата (напр. Bloomberg Terminal).
   - Имената на продуктите в отчета трябва да съвпадат с имената на услугите в портала. Ако някой не бъде разпознат, порталът ще ти каже кой.
3. Порталът сам открива колоните, дори под заглавни редове:
   - потребител: E-mail, Login/UUID или Name;
   - ползване: Last login, Logins, Hours или Minutes.
   Потребителите се разпознават по имейл, username или пълно име.
4. Резултатът:
   - **Unused licences** — без активност 90 дни преди датата на отчета, или изобщо липсват в отчета. Бутонът „Remove access“ маха лиценза от портала. При доставчика трябва да го откажеш отделно.
   - **Low use** — ползват се рядко. Кандидати за по-евтин лиценз.
   - **Accounts not managed** — доставчикът ги отчита (значи ги плащаш), а в портала ги няма.

Броят се само лицензите на човек (терминали, analytics). Общите data feeds и индекс лицензи не се броят. Границите се сменят в `.env`: `USAGE_UNUSED_DAYS=90`, `USAGE_LOW_LOGINS=2`, `USAGE_LOW_MINUTES=60`.

## 13. Месечни декларации към борсите (Exchange declarations)

1. Портал → **Exchange declarations** → **Manage access**. Добави борсите (напр. London Stock Exchange / LSE) и кой има достъп до данните им: потребител, платформа (Bloomberg, LSEG…), Professional/Non-professional, Display/Non-display, от–до.
   - Може и наведнъж от Excel/CSV с колони: Email, Exchange, Vendor, Subscriber type, Use, Start date, End date. Има бутон за шаблон.
   - Когато някой напусне или спре, натисни **End** с датата. Не триеш нищо, защото историята е доказателството при одит.
2. Всеки месец: отвори **Exchange declarations** → избери месеца. За всяка борса виждаш:
   - колко потребители да декларираш; брои се всеки, който е имал достъп поне един ден от месеца, по веднъж на категория;
   - разбивка по платформа;
   - кои са нови и кои са спрели;
   - предупреждения, напр. напуснал служител с още отворен достъп.
3. **Export Excel** дава обобщение и отделен лист с потребителите за всяка борса. С него подаваш декларацията.
4. **Mark submitted** (по желание с референтен номер) запазва точния списък, който си декларирал. Ако по-късно някой промени достъпа за този месец, порталът показва „Access changed since submission“.

## 14. Разпределение на разходите по отдели (Cost allocation)

Портал → **Cost allocation** → избери период (или Last month / Last quarter / Year to date). Фактурите от периода се разпределят по разходни центрове в EUR. Всяка сума минава по първото правило, което може да се приложи:
1. ред от фактурата с разходен център;
2. ред с потребител → неговият разходен център;
3. разделение на услугата, напр. „60% Rates Trading / 40% CC-400“ (поле Allocation split на услугата);
4. поравно между хората с лиценз за услугата;
5. разходният център, собственик на договора.

Каквото остане без правило, отива в **Unallocated** с причината, за да знаеш какво да допълниш.

**Export Excel for finance** дава три листа: по разходен център, матрица разходен център × доставчик, и детайл ред по ред с приложеното правило. Файлът е готов за осчетоводяване.

## 15. Одобрение на достъп на 2 стъпки (Provisioning Hub)

Заявка за достъп минава така:
1. **Line manager** на служителя одобрява или отказва (вижда я в Provisioning Hub → **Approvals**). Може да е с всяка роля, дори Viewer или Requester.
2. **Market data екипът** (Editor и Administrator) одобрява окончателно и достъпът се дава.

Особености:
- Ако служителят няма line manager, заявката отива направо при екипа.
- Ако мениджърът сам поиска достъп за свой човек („Manage → служител“), това се брои за неговото одобрение.
- Екипът може да реши и заявка, която още чака мениджъра.
- Отказът на всяка стъпка е окончателен.

Имейли (тръгват само ако `EMAIL_HOST` е попълнен в `.env`):
- до мениджъра: „имаш заявка“;
- до екипа: когато заявката стигне до тях;
- до служителя: „одобрено“ или „отказано“, с бележката.

Настройки за всеки клиент (Admin → Organizations):
- **Line manager approves first**: изключи го, ако клиентът иска само една стъпка.
- **Market data team mailbox**: общ имейл на екипа. Ако е празно, пишем на всички Editors и Administrators.

Line manager се задава на потребителя: Портал → Users → Manager (или колона `manager_username` при импорт).

## 16. Отчети (Reports) и роля Department head

Отчетите са в EUR и всеки има бутон **Export Excel** (и CSV) със същите числа като на екрана:
- **Access cost by user**: кой какви услуги има и колко струват годишно.
- **Services & prices**: цена на лиценз, брой хора, годишна цена.
- **Renewals & notice deadlines**: договорите, подредени по крайния срок за предизвестие (Decide now ≤ 30 дни, Plan review ≤ 90 дни).
- **Spend by vendor and year**: разход по доставчици по години и промяна спрямо миналата година (същите числа като Cost allocation).
- **Licence usage by user**: кой реално ползва лиценза си според отчетите на доставчиците и колко може да се спести.
- **Report builder**: свободен списък с избрани колони.

**Роля Department head** (напр. Head of Gas Trading):
- вижда **само Reports**, ограничени до неговите отдели, и Provisioning Hub (може да одобрява заявки като line manager);
- не вижда останалата част от портала и не може да променя нищо;
- Administrator задава отделите: Портал → Users → потребителя → Role: Department head → **Departments in reports** (Ctrl за няколко).

Market data екипът (Administrator, Editor) и Viewer виждат отчетите за цялата организация.

## 17. Всички видове повтарящи се разходи (не само пазарни данни)

Сайтът и порталът вече покриват всички повтарящи се разходи към доставчици, не само търговия и пазарни данни:
- нова страница **/who/industries/** (Индустрии) за енергетика, финанси, ИТ, производство, услуги и институции;
- в портала има нови видове доставчици (Software / SaaS, Information & research, Telecom & mobile, Cloud & hosting) и категории услуги (Software licence, Mobile plan, Subscription, Cloud / hosting);
- софтуерните лицензи и мобилните планове влизат в прегледа на неизползвани лицензи като лицензите за терминали;
- импортът на ползване разпознава експорта от Microsoft 365 (Admin center → Reports → Active users → Export).

След обновяване пуснете: `python manage.py migrate` (миграция 0028).

## 18. Настройки за клиенти извън трейдинга и демо данни

В Admin → Organizations → клиента:
- **Exchange declarations**: махнете отметката за клиенти, които не търгуват на борси. Страниците за борсови декларации изчезват от менюто.
- **Approving team**: името на екипа, който одобрява втората стъпка на заявките за достъп (напр. „IT team“, „Procurement“). По подразбиране е „Market data team“.

Демо организацията (slug `demo`) получава Microsoft 365, Adobe, Salesforce, мобилни планове и облак с договори, фактури и отчет за ползване. Локално това става само при `start_local`. На сървъра пуснете веднъж:

```bash
cd ~/portal_datanaut && /home/vulko99/.virtualenvs/portal_portal/bin/python manage.py migrate && /home/vulko99/.virtualenvs/portal_portal/bin/python manage.py add_demo_licences
```

Повторното пускане не дублира нищо.

## 19. Правни страници, съгласие, домейн и поща

Нови страници: `/bg/privacy/`, `/bg/terms/`, `/bg/data-processing/` (линкове във footer-а). Формата за контакт и калкулаторът искат отметка за съгласие; датата се пази в `consent_at` (миграция `landing 0004`).

Добави в `.env` на PythonAnywhere (празните ги попълни):

```
PUBLIC_CONTACT_EMAIL=clients@datanauthq.com
PRIVACY_EMAIL=clients@datanauthq.com
SECURITY_EMAIL=security@datanauthq.com
DEFAULT_FROM_EMAIL=support@datanauthq.com
SERVER_EMAIL=support@datanauthq.com
CONTACT_NOTIFY_EMAIL=clients@datanauthq.com
SITE_URL=https://app.datanauthq.com
COMPANY_LEGAL_NAME=DataNaut
COMPANY_REG_NUMBER=
COMPANY_ADDRESS=Sofia, Bulgaria
HOSTING_PROVIDER=PythonAnywhere
FOUNDER_NAME=
FOUNDER_LINKEDIN_URL=
```

Снимка на основателя: сложи квадратна снимка като `landing/static/landing/founder.jpg`, после `collectstatic` и Reload. Без снимка страницата „За DataNaut“ просто я пропуска.

Пощи (Zoho Mail, център за данни в ЕС – zoho.eu):

| Адрес | За какво е |
|---|---|
| `clients@datanauthq.com` | публичен контакт на сайта, в правните страници и за запитвания |
| `support@datanauthq.com` | подател на системните писма (напомняния, заявки за достъп, покани) |
| `security@datanauthq.com` | доклади за уязвимости (`security.txt`, страницата „Сигурност“) |

1. zoho.eu → Mail → добави домейна `datanauthq.com` и трите пощи. DNS записите (MX, SPF, DKIM), които Zoho показва, се добавят в Cloudflare → DNS.
2. В `.env` на PythonAnywhere (паролата е app password от Zoho, не основната):
   ```
   EMAIL_HOST=smtp.zoho.eu
   EMAIL_PORT=587
   EMAIL_HOST_USER=support@datanauthq.com
   EMAIL_HOST_PASSWORD=<app password от Zoho>
   ```
3. Reload и проба: покани потребител от портала → писмото трябва да дойде от `support@datanauthq.com`.

Публичният сайт (`datanauthq.com`) е в Cloudflare Pages (раздел 22). Порталът е на `app.datanauthq.com` (раздел 10). За банки и енергийни компании е по-добре хостингът на портала да е в ЕС: акаунт в eu.pythonanywhere.com.

## 20. Сигурност: криптиране, бекъп извън сървъра, проверки

### Еднократно, при първото качване на тази версия

1. Обнови кода и **библиотеките** (има поправки на уязвимости). Тази версия изисква `pip install`:

```bash
cd ~/portal_datanaut && git pull && /home/vulko99/.virtualenvs/portal_portal/bin/pip install -r requirements.txt && /home/vulko99/.virtualenvs/portal_portal/bin/python manage.py migrate && /home/vulko99/.virtualenvs/portal_portal/bin/python manage.py collectstatic --noinput
```

2. Създай ключове за криптиране:

```bash
cd ~/portal_datanaut && /home/vulko99/.virtualenvs/portal_portal/bin/python manage.py generate_keys
```

Копирай двата реда (`DATA_ENCRYPTION_KEYS=...` и `BACKUP_ENCRYPTION_KEY=...`) в `.env`. **Запази ги и в password manager (Bitwarden, 1Password).** Без тях бекъпите не могат да се възстановят.

3. Web → **Reload**, после криптирай вече качените файлове:

```bash
cd ~/portal_datanaut && /home/vulko99/.virtualenvs/portal_portal/bin/python manage.py encrypt_files --rotate
```

### Бекъп извън сървъра (Backblaze B2 – 10 GB безплатно, сървъри в ЕС)

1. Регистрация в backblaze.com → при създаване на акаунта избери регион **EU Central**.
2. **Buckets → Create a Bucket**: име `datanaut-backups-<нещо-уникално>`, **Private**, Default Encryption: **Enable**.
3. В bucket-а → **Lifecycle Settings** → „Keep only the last version“ и изтриване след 35 дни.
4. **Application Keys → Add a New Application Key**: достъп само до този bucket, Read and Write. Запиши `keyID` и `applicationKey` (показва се веднъж).
5. В `.env`:

```
BACKUP_S3_ENDPOINT=https://s3.eu-central-003.backblazeb2.com
BACKUP_S3_REGION=eu-central-003
BACKUP_S3_BUCKET=datanaut-backups-...
BACKUP_S3_ACCESS_KEY=<keyID>
BACKUP_S3_SECRET_KEY=<applicationKey>
```

(Endpoint-ът се вижда в страницата на bucket-а; цифрите след `eu-central-` може да са различни.) Безплатният акаунт в PythonAnywhere не стига до външни адреси извън списъка им – за това трябва платен план.

6. Проба: `python manage.py backup_data` трябва да напише „Off-site copy: …“.

### Имейл при грешка

В `.env`: `ERROR_EMAILS=support@datanauthq.com` (може няколко, със запетая). Нужен е попълнен `EMAIL_HOST`. Идва имейл при грешка 500 на сървъра и при неуспешен бекъп.

### Автоматична задача (смени командата в Tasks)

```
cd /home/vulko99/portal_datanaut && /home/vulko99/.virtualenvs/portal_portal/bin/python manage.py send_renewal_reminders && /home/vulko99/.virtualenvs/portal_portal/bin/python manage.py backup_data && /home/vulko99/.virtualenvs/portal_portal/bin/python manage.py purge_old_logs
```

`purge_old_logs` трие историята на входовете по-стара от 90 дни (така пише в политиката за поверителност).

### Веднъж месечно: проба за възстановяване

```bash
cd ~/portal_datanaut && /home/vulko99/.virtualenvs/portal_portal/bin/python manage.py restore_backup $(ls -t backups/*.dnb | head -1) --extract-to /tmp/restore-test && ls -R /tmp/restore-test | head && rm -rf /tmp/restore-test
```

Ако се разархивира без грешка, бекъпът е годен. Запиши датата – банките питат кога е тестван последно.

### Край на договор с клиент

```bash
cd ~/portal_datanaut && /home/vulko99/.virtualenvs/portal_portal/bin/python manage.py offboard_organization <slug> --export ~/exports
```

Изпрати ZIP-а на клиента по защитен канал. След потвърждение от тях:

```bash
cd ~/portal_datanaut && /home/vulko99/.virtualenvs/portal_portal/bin/python manage.py offboard_organization <slug> --delete --confirm <slug>
```

Изпрати им писмено потвърждение за изтриването. Копията в бекъпите изчезват сами до 35 дни.

### Какво се промени за потребителите

- Изход след 30 минути без активност. Администраторът на клиента го сменя в **Security** (15 мин – 2 часа).
- В **Security** всеки вижда последните си входове, администраторът – историята на цялата организация (вкл. неуспешни опити и блокирания).
- Качените файлове се проверяват по съдържание, не само по разширение.
- Шрифтовете, Bootstrap и Chart.js вече са на нашия сървър – няма заявки към Google или CDN.

### GitHub

При всяко качване GitHub пуска тестовете и проверка за уязвими библиотеки (таб **Actions**). Веднъж седмично Dependabot отваря pull request, ако има поправка на библиотека. В репото → **Settings → Code security** включи **Dependabot alerts**.

## 21. Пакет за сигурност и страница „Сигурност“

- Публична страница: `/bg/security/` и `/en/security/` (връзка във footer-а); `/.well-known/security.txt` за изследователи.
- Документи за клиенти: `security/pdf/`. Кога се изпраща всеки и какво трябва да е направено преди това: `security/README_BG.md`.
- След преместване на **eu.pythonanywhere.com** добави в `.env`: `DATA_REGION=EU – Frankfurt, Germany` и Reload. Тогава страниците „Сигурност“ и „Обработване на данни“ показват местоположението.
- Когато `BACKUP_S3_*` е попълнен, Backblaze се появява автоматично като подизпълнител в политиката за поверителност и в DPA.
- Минималната дължина на нова парола вече е 12 знака (старите пароли продължават да работят).

## 22. Публичният сайт в Cloudflare Pages (порталът остава в PythonAnywhere)

Маркетинговият сайт (EN/BG/DE) се качва като статичен сайт в Cloudflare. Порталът, входът, импортът и таблата остават в PythonAnywhere.

### Обновяване на статичния сайт (след всяка промяна по сайта)

На твоя компютър, в папката на проекта:

```bash
python manage.py export_static
```

Командата прави папка `static_site/` с всички страници на трите езика. Накрая проверява за счупени линкове, стари адреси и непреведен текст. Ако напише `Check passed`, качи промяната в GitHub (commit + push). Cloudflare публикува сам.

### Еднократно: Resend (праща запитванията от формите на имейл)

Формата за контакт и формата в ROI калкулатора пращат по едно писмо до `clients@datanauthq.com`. Подател е `support@datanauthq.com`, а Reply-To е имейлът на клиента, така че „Отговори“ отива директно при него. Resend е безплатен до 3000 писма месечно.

1. resend.com → регистрация → **Domains → Add domain** → `datanauthq.com`, регион **EU (Ireland)**.
2. Resend показва 3–4 DNS записа (DKIM, SPF и MX за поддомейна `send`). Добави ги в Cloudflare → `datanauthq.com` → **DNS → Records**, всеки като **DNS only** (сиво облаче). Те не пипат MX записите на Zoho за самия домейн.
3. В Resend натисни **Verify**. Изчакай статус **Verified** (обикновено няколко минути).
4. **API Keys → Create API key** → Permission: **Sending access**, Domain: `datanauthq.com`. Копирай ключа (`re_...`). Показва се само веднъж.

### Еднократно: Cloudflare Pages

1. dash.cloudflare.com → **Workers & Pages → Create → Pages → Connect to Git**. Избери репото `portal_datanaut`, клон `main`.
2. Настройки на build-а:
   - Framework preset: **None**
   - Build command: *(празно)*
   - Build output directory: `/`
   - Root directory (Advanced): `static_site`
3. **Settings → Variables and Secrets → Add** (Production): име `RESEND_API_KEY`, тип **Secret**, стойност = ключът от Resend. После **Deployments → Retry deployment**.
4. Проба: отвори `https://datanauthq.com/bg/contact/`, изпрати запитване. Трябва да видиш страницата „Запитването е получено“ и писмото да пристигне в `clients@datanauthq.com`. Ако излезе грешка: **Deployments → последният → Functions → Real-time logs**. `RESEND_API_KEY is not set` значи, че ключът липсва или деплоймънтът е отпреди него. `Resend answered 403` значи, че домейнът още не е Verified.
   - По избор: Secret/променлива `CONTACT_TO` праща писмата на друг адрес, например докато пощата в Zoho не е готова.
5. Собствен домейн: **Custom domains → Set up a domain → datanauthq.com**.

Алтернатива без Git: `cd static_site` и после `npx wrangler pages deploy . --project-name datanaut`. Командата трябва да се пусне от папката `static_site`, за да се качи и функцията за формата.

### Какво прави всеки файл в `static_site/`

| Файл | За какво е |
|---|---|
| `en/ bg/ de/…/index.html` | страниците (48 бр.) |
| `static/` | шрифтове, картинки, JS на калкулатора |
| `functions/api/contact.js` | приема формите и ги праща на имейл през Resend |
| `_redirects` | `/` → `/en/` |
| `_headers` | защитни хедъри (HSTS, X-Frame-Options, CSP…) |
| `404.html` | страница „Не е намерена“ |
| `.well-known/security.txt` | контакт за доклади за уязвимости |

Не редактирай файловете в `static_site/` на ръка. Командата ги изтрива и създава наново при всяко пускане.

### Настройки в `.env` (по избор)

- `PORTAL_BASE_URL`: накъде водят линковете „Client portal“. По подразбиране е същото като `SITE_URL` (`https://app.datanauthq.com`). Докато `app.datanauthq.com` не работи, сложи `PORTAL_BASE_URL=https://vulko99.pythonanywhere.com` и пусни `export_static` отново.
- `STATIC_SITE_URL=https://datanauthq.com`: адресът на сайта в `security.txt`.

### Разлики спрямо сайта в PythonAnywhere

- Запитванията идват като имейл в `clients@`, не се пазят в Django admin.
- В ROI калкулатора Excel файлът се прави в браузъра. Бутонът за PDF отваря печат („Запази като PDF“).
- Правните страници на немски са на английски, с бележка, че английската версия е обвързваща.

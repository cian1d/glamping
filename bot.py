import telebot  # Рекомендую установить: pip install pyTelegramBotAPI
import sqlite3
from dotenv import load_dotenv
from telebot import types
import os
from threading import Timer # Чтобы подождать, пока все фото из альбома дойдут

# Загружаем переменные из .env в окружение системы
load_dotenv()

# Читаем токен
TOKEN = os.getenv('TELEGRAM_TOKEN')
bot = telebot.TeleBot(TOKEN)

# Кто сейчас загружает фото? {chat_id: house_id}
user_upload_state = {}
# Хранилище для медиа: {media_group_id: [file_ids]}
album_data = {}

# {chat_id: {'service_id': 1, 'field': 'name'}}
edit_service_state = {}

# Читаем ID админа (или ник)
raw_admin_ids = os.getenv('ADMIN_NICKNAME') or ''
chat_ids = [s.strip() for s in raw_admin_ids.split(',') if s.strip()]

# --- НОВЫЙ БЛОК ОГРАНИЧЕНИЯ ДОСТУПА ---

# 1. Обработчик для всех, кого НЕТ в списке (сообщения)
@bot.message_handler(func=lambda message: str(message.from_user.id) not in chat_ids)
def access_denied(message):
    bot.send_message(message.chat.id, "❌ Доступ запрещен. Вы не являетесь администратором.")
    print(f"[AUTH] Попытка доступа от ID: {message.from_user.id}")

def get_img_base():
    if os.path.exists('/data'):
        return '/data/img'
    return 'static/img'

def get_holidays_path():
    if os.path.exists('/data'):
        return '/data/holidays.json'
    return 'data/holidays.json'

def load_holidays():
    import json
    path = get_holidays_path()
    if os.path.exists(path):
        with open(path, 'r') as f:
            return json.load(f)
    return []

def save_holidays(holidays):
    import json
    path = get_holidays_path()
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    with open(path, 'w') as f:
        json.dump(sorted(set(holidays)), f)

def fmt_date(d):
    try:
        from datetime import datetime
        return datetime.strptime(d, '%Y-%m-%d').strftime('%d.%m.%Y')
    except Exception:
        return d

def get_db_connection():
    if os.path.exists('/data'):
        db_path = '/data/glamping.db'
    else:
        db_path = 'data/glamping.db'
    print(db_path)

    conn = sqlite3.connect(db_path, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn

def cleanup_old_bookings(days=14):
    from datetime import datetime, timedelta

    cutoff = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')
    conn = get_db_connection()
    try:
        cursor = conn.execute(
            'DELETE FROM bookings WHERE date(check_out) < date(?)',
            (cutoff,)
        )
        conn.commit()
        deleted = cursor.rowcount
        if deleted:
            print(f"[CLEANUP] Удалено старых броней (check_out < {cutoff}): {deleted}")
        return deleted
    except Exception as e:
        print(f"[CLEANUP] Ошибка очистки броней: {e}")
        return 0
    finally:
        conn.close()



# Команда /start
@bot.message_handler(commands=['start'])
def start(message):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    btn1 = types.KeyboardButton("📋 Все бронирования")
    btn2 = types.KeyboardButton("🏠 Все домики")
    btn3 = types.KeyboardButton("✨ Все доп. услуги")
    btn4 = types.KeyboardButton("🎉 Праздничные дни")
    markup.add(btn1, btn2, btn3, btn4)
    bot.send_message(message.chat.id, "Привет! Я бот-администратор.", reply_markup=markup)


# Обработка текстовых кнопок
@bot.message_handler(content_types=['text'])
def handle_text(message):
    chat_id = message.chat.id
    state = edit_service_state.get(chat_id)

    # --- ЛОГИКА ДОБАВЛЕНИЯ И РЕДАКТИРОВАНИЯ ---
    if state:
        # Если мы на этапе пошагового добавления новой услуги
        if 'step' in state:
            step = state['step']

            if step == 'name':
                state['name'] = message.text
                state['step'] = 'description'
                bot.send_message(chat_id, "Введите <b>описание</b> новой услуги:", parse_mode='HTML')

            elif step == 'description':
                state['description'] = message.text
                state['step'] = 'price'
                bot.send_message(chat_id, "Введите <b>стоимость</b> услуги (только число):", parse_mode='HTML')

            elif step == 'price':
                if not message.text.isdigit():
                    bot.send_message(chat_id, "❌ Ошибка! Введите цену цифрами:")
                    return
                state['price'] = int(message.text)
                state['step'] = 'photo'
                bot.send_message(chat_id, "Теперь отправьте <b>фотографию</b> для этой услуги:", parse_mode='HTML')
            return  # Выходим, чтобы не срабатывали проверки кнопок ниже

        # Если мы в режиме редактирования конкретного поля (твой старый код)
        elif 'field' in state:
            field = state['field']
            service_id = state['service_id']
            new_value = message.text

            if field == 'price':
                if not new_value.isdigit():
                    bot.send_message(chat_id, "❌ Цена должна быть числом:")
                    return
                new_value = int(new_value)

            conn = get_db_connection()
            conn.execute(f'UPDATE services SET {field} = ? WHERE id = ?', (new_value, service_id))
            conn.commit()
            conn.close()

            del edit_service_state[chat_id]
            bot.send_message(chat_id, "✅ Данные успешно обновлены!")
            show_services(message)
            return

    # --- ОБЫЧНЫЕ КНОПКИ МЕНЮ ---
    if message.text == "📋 Все бронирования":
        show_bookings(message)
    elif message.text == "🏠 Все домики":
        show_houses(message)
    elif message.text == "✨ Все доп. услуги":
        show_services(message)
    elif message.text == "🎉 Праздничные дни":
        show_holidays(message)


def show_services(message):
    conn = get_db_connection()
    # Получаем все услуги из таблицы services
    services = conn.execute('SELECT id, name FROM services').fetchall()
    conn.close()

    if not services:
        bot.send_message(message.chat.id, "Список дополнительных услуг пока пуст.")
        return

    # Формируем текстовый список
    services_text = "<b>✨ Дополнительные услуги глэмпинга:</b>\n\n"
    markup = types.InlineKeyboardMarkup()

    for idx, service in enumerate(services, 1):
        services_text += f"{idx}. {service['name']}\n"

        # Создаем кнопку для каждой услуги
        # Пока оставляем callback_data='none', чтобы они были "мертвыми"
        btn = types.InlineKeyboardButton(
            text=f"⚙️ {service['name']}",
            callback_data=f"service_detail_{service['id']}"
        )
        markup.add(btn)
    # В конце функции show_services, перед отправкой сообщения:
    btn_add = types.InlineKeyboardButton("➕ Добавить новую услугу", callback_data="add_service_start")
    markup.add(btn_add)

    bot.send_message(
        message.chat.id,
        services_text,
        parse_mode='HTML',
        reply_markup=markup
    )

#5
# @bot.callback_query_handler(func=lambda call: True)
# def debug_any_callback(call):
#     print(f"[CB] from={call.from_user.id} data={call.data!r}", flush=True)
#     try:
#         bot.answer_callback_query(call.id, text="OK", show_alert=False)
#     except Exception as e:
#         print(f"[CB_ERR] {e}", flush=True)


@bot.callback_query_handler(func=lambda call: call.data == "add_service_start")
def add_service_start(call):
    edit_service_state[call.message.chat.id] = {'step': 'name'}
    bot.send_message(call.message.chat.id, "Введите название новой услуги:")



@bot.callback_query_handler(func=lambda call: call.data.startswith('service_detail_'))
def callback_service_detail(call):
    # Извлекаем ID услуги из callback_data (например, "service_detail_1" -> 1)
    service_id = int(call.data.split('_')[2])

    conn = get_db_connection()
    service = conn.execute('SELECT * FROM services WHERE id = ?', (service_id,)).fetchone()
    conn.close()

    if service:
        image_path = os.path.join(get_img_base(), 'services', service['image_filename']) if service['image_filename'] else None

        caption = (
            f"✨ <b>{service['name']}</b>\n\n"
            f"📝 {service['description']}\n\n"
            f"💰 <b>Стоимость:</b> {service['price']} ₽"
        )

        markup = types.InlineKeyboardMarkup()
        # Кнопка возврата к общему списку услуг
        btn_back = types.InlineKeyboardButton("⬅️ Назад к услугам", callback_data="show_all_services")
        btn_edit = types.InlineKeyboardButton("📝 Редактировать", callback_data=f"edit_service_{service['id']}")
        markup.add(btn_back, btn_edit)

        # Проверяем, существует ли файл, прежде чем отправлять
        if image_path and os.path.isfile(image_path):
            with open(image_path, 'rb') as photo:
                bot.send_photo(
                    call.message.chat.id,
                    photo,
                    caption=caption,
                    parse_mode='HTML',
                    reply_markup=markup
                )
        else:
            # Если фото нет, отправляем просто текст
            bot.send_message(
                call.message.chat.id,
                caption + "\n\n<i>(Изображение не найдено)</i>",
                parse_mode='HTML',
                reply_markup=markup
            )

        # Удаляем старое сообщение со списком, чтобы не засорять чат (опционально)
        bot.delete_message(call.message.chat.id, call.message.message_id)

@bot.callback_query_handler(func=lambda call: call.data == "show_all_services")
def callback_back_to_services(call):
    # 1. Удаляем сообщение с деталями услуги (фото + описание)
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception as e:
        print(f"Ошибка при удалении сообщения: {e}")

    # 2. Вызываем функцию показа всех услуг
    # Мы передаем call.message, так как show_services ожидает объект сообщения
    show_services(call.message)


@bot.callback_query_handler(func=lambda call: call.data.startswith('edit_service_'))
def callback_edit_service_choice(call):
    service_id = int(call.data.split('_')[2])

    markup = types.InlineKeyboardMarkup()
    # В функции callback_edit_service_choice добавь:
    btn_photo = types.InlineKeyboardButton("Фотографию", callback_data=f"edit_field_{service_id}_image_filename")
    btn_name = types.InlineKeyboardButton("Название", callback_data=f"edit_field_{service_id}_name")
    btn_desc = types.InlineKeyboardButton("Описание", callback_data=f"edit_field_{service_id}_description")
    btn_price = types.InlineKeyboardButton("Цена", callback_data=f"edit_field_{service_id}_price")
    btn_back = types.InlineKeyboardButton("⬅️ Отмена", callback_data=f"service_detail_{service_id}")

    markup.add(btn_photo, btn_name, btn_desc)
    markup.add(btn_price)
    markup.add(btn_back)

    btn_delete = types.InlineKeyboardButton("🗑 Удалить услугу", callback_data=f"delete_service_{service_id}")
    markup.add(btn_delete)

    try:
        bot.edit_message_caption(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            caption="<b>Что именно вы хотите изменить?</b>",
            parse_mode='HTML',
            reply_markup=markup
        )
    except Exception:
        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text="<b>Что именно вы хотите изменить?</b>",
            parse_mode='HTML',
            reply_markup=markup
        )


@bot.callback_query_handler(func=lambda call: call.data.startswith('delete_service_'))
def callback_delete_service(call):
    service_id = int(call.data.split('_')[2])

    conn = get_db_connection()
    # Сначала узнаем имя для уведомления и имя файла картинки для удаления
    service = conn.execute('SELECT name, image_filename FROM services WHERE id = ?', (service_id,)).fetchone()

    if service:
        # Удаляем запись из базы
        conn.execute('DELETE FROM services WHERE id = ?', (service_id,))
        conn.commit()

        # Удаляем физический файл картинки, если он есть
        if service['image_filename']:
            path = os.path.join(get_img_base(), 'services', service['image_filename'])
            if os.path.exists(path):
                os.remove(path)

        bot.answer_callback_query(call.id, f"Услуга '{service['name']}' удалена")

    conn.close()

    # Возвращаемся к списку
    bot.delete_message(call.message.chat.id, call.message.message_id)
    show_services(call.message)


@bot.callback_query_handler(func=lambda call: call.data.startswith('edit_field_'))
def callback_field_selected(call):
    parts = call.data.split('_')
    # edit_field_{service_id}_{field} — field может содержать '_' (image_filename)
    service_id = int(parts[2])
    field = '_'.join(parts[3:])  # всё после service_id

    edit_service_state[call.message.chat.id] = {'service_id': service_id, 'field': field}

    if field == 'image_filename':
        bot.send_message(call.message.chat.id, "Отправьте новое фото для услуги:")
    else:
        field_names = {'name': 'новое название', 'description': 'новое описание', 'price': 'новую цену'}
        bot.send_message(call.message.chat.id, f"Введите {field_names.get(field, field)} для услуги:")




def show_houses(message):
    conn = get_db_connection()
    houses = conn.execute('SELECT id, name FROM houses').fetchall()
    conn.close()

    if not houses:
        bot.send_message(message.chat.id, "В базе пока нет домиков.")
        return

    text = "🏠 <b>Список всех домиков:</b>\n\n"
    markup = types.InlineKeyboardMarkup(row_width=2)  # Кнопки будут по 2 в ряд

    house_buttons = []
    for house in houses:
        text += f"• {house['name']}\n"
        # Создаем кнопку. Пока оставляем callback_data пустой или формальной
        btn = types.InlineKeyboardButton(text=house['name'], callback_data=f"house_info_{house['id']}")
        house_buttons.append(btn)

    markup.add(*house_buttons)
    markup.add(types.InlineKeyboardButton("➕ Добавить новый домик", callback_data="add_house_start"))

    bot.send_message(message.chat.id, text, parse_mode='HTML', reply_markup=markup)

#ДО СЮДА
@bot.callback_query_handler(func=lambda call: call.data.startswith('house_info_'))
def debug_house_details(call):
    chat_id = call.message.chat.id
    house_id = call.data.split('_')[2]

    def log_chat(msg):
        try:
            bot.send_message(chat_id, f"🪵 <code>{msg}</code>", parse_mode='HTML')
        except Exception:
            pass

    log_chat(f"1. callback получен: data={call.data}, from={call.from_user.id}")

    try:
        bot.answer_callback_query(call.id, text="Загружаю...")
        log_chat("2. answer_callback_query OK")
    except Exception as e:
        log_chat(f"2. answer_callback_query ERR: {e}")

    try:
        conn = get_db_connection()
        house = conn.execute('SELECT * FROM houses WHERE id = ?', (house_id,)).fetchone()
        conn.close()
        log_chat(f"3. БД OK: found={bool(house)}")
    except Exception as e:
        log_chat(f"3. БД ERR: {e}")
        return

    if not house:
        log_chat("4. Домик не найден в БД")
        return

    caption = (
        f"🏠 <b>{house['name']}</b>\n\n"
        f"🖋️ {house['short_description']}\n\n"
        f"📝 {house['description']}\n\n"
        f"🎯 {house['features']}\n\n"
        f"💰 <b>Цена:</b> {house['price_per_night']} руб/ночь"
    )

    markup = types.InlineKeyboardMarkup()
    markup.row(
        types.InlineKeyboardButton("📝 Редактировать", callback_data=f"edit_house_{house_id}"),
        types.InlineKeyboardButton("⬅️ К списку домиков", callback_data="back_to_houses")
    )

    house_folder = os.path.join(get_img_base(), f'houses/house{house_id}')
    log_chat(f"4. папка фото: {house_folder}, exists={os.path.exists(house_folder)}")

    media = []
    if os.path.exists(house_folder):
        files = sorted(os.listdir(house_folder))
        log_chat(f"5. файлы: {files[:10]}")
        for img_name in files[:10]:
            if img_name.lower().endswith(('.jpg', '.jpeg', '.png')):
                p = os.path.join(house_folder, img_name)
                try:
                    size = os.path.getsize(p)
                    with open(p, 'rb') as f:
                        media.append(types.InputMediaPhoto(f.read()))
                    log_chat(f"   + {img_name} ({size} bytes)")
                except Exception as e:
                    log_chat(f"   ! файл ERR {img_name}: {e}")

    if media:
        try:
            bot.send_media_group(chat_id, media)
            log_chat(f"6. send_media_group OK ({len(media)} фото)")
        except Exception as e:
            log_chat(f"6. send_media_group ERR: {e}")

    try:
        bot.send_message(chat_id, caption, parse_mode='HTML', reply_markup=markup)
        log_chat("7. карточка отправлена OK")
    except Exception as e:
        log_chat(f"7. send_message ERR: {e}")
#ВСЕ ЧТО ВЫШЕ ПОТОМ УДАЛИТЬ

@bot.callback_query_handler(func=lambda call: call.data.startswith('house_info_'))
def show_house_details(call):
    try:
        bot.answer_callback_query(call.id)
    except Exception:
        pass

    house_id = call.data.split('_')[2]

    try:
        conn = get_db_connection()
        try:
            house = conn.execute('SELECT * FROM houses WHERE id = ?', (house_id,)).fetchone()
        finally:
            conn.close()
    except Exception as e:
        print(f"[HOUSE] Ошибка БД для house_id={house_id}: {e}")
        bot.send_message(call.message.chat.id, "❌ Ошибка при чтении домика из БД.")
        return

    if not house:
        bot.send_message(call.message.chat.id, "Домик не найден.")
        return

    caption = (
        f"🏠 <b>{house['name']}</b>\n\n"
        f"🖋️ {house['short_description']}\n\n"
        f"📝 {house['description']}\n\n"
        f"🎯 {house['features']}\n\n"
        f"💰 <b>Цена:</b> {house['price_per_night']} руб/ночь"
    )

    markup = types.InlineKeyboardMarkup()
    btn_edit = types.InlineKeyboardButton("📝 Редактировать", callback_data=f"edit_house_{house_id}")
    btn_back = types.InlineKeyboardButton("⬅️ К списку домиков", callback_data="back_to_houses")
    markup.row(btn_edit, btn_back)

    house_folder = os.path.join(get_img_base(), f'houses/house{house_id}')
    media = []

    try:
        if os.path.exists(house_folder):
            images = sorted([
                f for f in os.listdir(house_folder)
                if f.lower().endswith(('.jpg', '.jpeg', '.png'))
            ])
            for img_name in images[:10]:
                photo_path = os.path.join(house_folder, img_name)
                if os.path.isfile(photo_path) and os.path.getsize(photo_path) > 0:
                    with open(photo_path, 'rb') as f:
                        media.append(types.InputMediaPhoto(f.read()))

        if media:
            try:
                bot.send_media_group(call.message.chat.id, media)
            except Exception as media_err:
                print(f"[HOUSE] Не удалось отправить альбом house_id={house_id}: {media_err}")
                caption += "\n\n<i>(Не удалось загрузить фотоальбом)</i>"

        bot.send_message(call.message.chat.id, caption, parse_mode='HTML', reply_markup=markup)
    except Exception as e:
        print(f"[HOUSE] Критическая ошибка house_id={house_id}: {e}")
        bot.send_message(call.message.chat.id, f"Ошибка при загрузке данных домика.\nОшибка: {e}")


# Не забудь добавить этот обработчик для кнопки "Назад", если его еще нет
@bot.callback_query_handler(func=lambda call: call.data == "back_to_houses")
def callback_back_to_houses(call):
    # Удаляем или редактируем старое сообщение, чтобы не плодить мусор, и показываем список
    bot.delete_message(call.message.chat.id, call.message.message_id)
    show_houses(call.message)


@bot.callback_query_handler(func=lambda call: call.data.startswith('edit_house_'))
def choose_edit_field(call):
    house_id = call.data.split('_')[2]
    markup = types.InlineKeyboardMarkup(row_width=1)
    # Добавь это в список кнопок в choose_edit_field
    markup.add(types.InlineKeyboardButton("🖼 Изменить все фото", callback_data=f"edit_images_{house_id}"))

    # ПРОВЕРЬ ЭТОТ СПИСОК: второе значение должно совпадать с именем колонки в БД
    fields = [
        ("Название", "name"),
        ("Короткое описание", "short_description"),
        ("Полное описание", "description"),
        ("Характеристики", "features"),
        ("Цена за ночь", "price_per_night")  # Было "price", стало "price_per_night"
    ]

    for text, db_column in fields:
        markup.add(types.InlineKeyboardButton(text, callback_data=f"editf_{db_column}_{house_id}"))
    # Добавь эту кнопку в список или сразу после цикла в функции choose_edit_field
    markup.add(types.InlineKeyboardButton("🗑 УДАЛИТЬ ДОМИК", callback_data=f"delete_confirm_{house_id}"))

    markup.add(types.InlineKeyboardButton("⬅️ Назад к домику", callback_data=f"house_info_{house_id}"))

    bot.edit_message_text(
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        text="<b>Что именно вы хотите изменить?</b>",
        parse_mode='HTML',
        reply_markup=markup
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith('editf_'))
def request_new_value(call):

    parts = call.data.split('_')
    house_id = parts[-1]
    column = "_".join(parts[1:-1])

    msg = bot.send_message(call.message.chat.id, f"Введите новое значение:")
    bot.register_next_step_handler(msg, save_value, column, house_id)
    bot.answer_callback_query(call.id)


def save_value(message, column, house_id):
    new_value = message.text

    val_to_save = new_value

    if column == "price_per_night":
        if new_value.isdigit():
            val_to_save = int(new_value)
        else:
            bot.send_message(message.chat.id, "❌ Цена должна быть числом!")
            return

    try:
        conn = get_db_connection()

        # Печатаем финальный запрос для проверки
        query = f"UPDATE houses SET {column} = ? WHERE id = ?"

        cursor = conn.execute(query, (val_to_save, house_id))
        conn.commit()

        # Проверяем, сколько строк реально изменилось
        rows_affected = cursor.rowcount
        conn.close()

        if rows_affected == 0:
            bot.send_message(message.chat.id,
                             "⚠ База не выдала ошибку, но запись не обновилась (возможно, неверный ID).")
        else:
            bot.send_message(message.chat.id, f"✅ Сохранено! {column} теперь: {val_to_save}")

    except Exception as e:
        bot.send_message(message.chat.id, f"❌ Ошибка: {e}")


import os
import shutil

@bot.callback_query_handler(func=lambda call: call.data.startswith('edit_images_'))
def request_new_images(call):
    house_id = call.data.split('_')[2]
    # Включаем режим ожидания фото для этого пользователя
    user_upload_state[call.message.chat.id] = house_id

    bot.send_message(call.message.chat.id,
                     "📷 <b>Режим загрузки фото включен.</b>\n\n"
                     "Пришлите альбом с фотографиями прямо сейчас.\n"
                     "Первое фото станет обложкой.",
                     parse_mode='HTML')
    bot.answer_callback_query(call.id)


# Этот обработчик теперь ловит ВСЕ фото, если пользователь в режиме загрузки
# Теперь слушаем и фото, и документы (файлы)
@bot.message_handler(content_types=['photo', 'document'])
def handle_universal_upload(message):
    chat_id = message.chat.id

    # --- СИТУАЦИЯ 1: ЗАГРУЗКА ДЛЯ ДОМИКОВ ---
    if chat_id in user_upload_state:
        # Твой текущий код для домиков
        file_id = None
        if message.content_type == 'photo':
            file_id = message.photo[-1].file_id
        elif message.content_type == 'document':
            if message.document.mime_type and message.document.mime_type.startswith('image/'):
                file_id = message.document.file_id
            else:
                bot.send_message(chat_id, "❌ Это не изображение.")
                return

        house_id = user_upload_state[chat_id]
        m_group_id = message.media_group_id if message.media_group_id else f"single_{message.message_id}"

        if m_group_id not in album_data:
            album_data[m_group_id] = []
            Timer(2.0, finalize_images_upload, args=[m_group_id, chat_id, house_id]).start()

        album_data[m_group_id].append({'message_id': message.message_id, 'file_id': file_id})
        print(f"[LOG] Фото для ДОМА {house_id} получено")
        return  # Важно: выходим, чтобы не идти в логику услуг

    # --- СИТУАЦИЯ 2: ЗАГРУЗКА ДЛЯ УСЛУГ ---
    state = edit_service_state.get(chat_id)
    if state:
        if message.content_type != 'photo':
            bot.send_message(chat_id, "Для услуг отправляйте обычное фото (не файл).")
            return

        file_id = message.photo[-1].file_id
        file_info = bot.get_file(file_id)
        downloaded = bot.download_file(file_info.file_path)

        if state.get('step') == 'photo':
            # Создание новой услуги — сохраняем фото и пишем в БД
            filename = f"serv_{message.message_id}.jpg"
            for folder in [os.path.join(get_img_base(), 'services'), 'static/img/services']:
                os.makedirs(folder, exist_ok=True)
                with open(os.path.join(folder, filename), 'wb') as f:
                    f.write(downloaded)

            conn = get_db_connection()
            conn.execute(
                'INSERT INTO services (name, description, price, image_filename) VALUES (?, ?, ?, ?)',
                (state['name'], state['description'], state['price'], filename)
            )
            conn.commit()
            conn.close()

            del edit_service_state[chat_id]
            bot.send_message(chat_id, f"✅ Услуга «{state['name']}» добавлена!")
            show_services(message)

        elif state.get('field') == 'image_filename':
            # Обновление фото существующей услуги
            service_id = state['service_id']
            filename = f"serv_{message.message_id}.jpg"
            for folder in [os.path.join(get_img_base(), 'services'), 'static/img/services']:
                os.makedirs(folder, exist_ok=True)
                with open(os.path.join(folder, filename), 'wb') as f:
                    f.write(downloaded)

            conn = get_db_connection()
            conn.execute('UPDATE services SET image_filename = ? WHERE id = ?', (filename, service_id))
            conn.commit()
            conn.close()

            del edit_service_state[chat_id]
            bot.send_message(chat_id, "✅ Фото услуги обновлено!")
            show_services(message)
        return

    # Если мы ни в каком режиме
    # bot.send_message(chat_id, "Чтобы загрузить фото, сначала выберите объект в меню.")


def finalize_images_upload(m_group_id, chat_id, house_id):
    try:
        photos = album_data.get(m_group_id)
        if not photos: return

        # КЛЮЧЕВОЙ МОМЕНТ: Сортируем список по message_id
        # Теперь первая выбранная тобой фотка гарантированно будет под индексом 0
        photos.sort(key=lambda x: x['message_id'])

        if chat_id in user_upload_state:
            del user_upload_state[chat_id]

        target_dir = os.path.join(get_img_base(), f'houses/house{house_id}')
        if os.path.exists(target_dir):
            shutil.rmtree(target_dir)
        os.makedirs(target_dir)

        # Удаляем старые фото и из static/img (актуально на сервере)
        static_dir = os.path.join('static/img', f'houses/house{house_id}')
        if static_dir != target_dir and os.path.exists(static_dir):
            shutil.rmtree(static_dir)
        os.makedirs(static_dir, exist_ok=True)

        print(f"[LOG] Сохраняю {len(photos)} фото в строгом порядке для дома {house_id}")

        for i, photo in enumerate(photos):
            file_info = bot.get_file(photo['file_id'])
            downloaded_file = bot.download_file(file_info.file_path)

            # Теперь index 0 — это точно первая отправленная картинка
            filename = "cover.jpg" if i == 0 else f"image{i}.jpg"

            with open(os.path.join(target_dir, filename), 'wb') as f:
                f.write(downloaded_file)
            # Дублируем в static/img чтобы сайт сразу видел новые фото
            if static_dir != target_dir:
                with open(os.path.join(static_dir, filename), 'wb') as f:
                    f.write(downloaded_file)
            print(f"[LOG] Сохранен {filename} (msg_id: {photo['message_id']})")

        bot.send_message(chat_id, f"✅ Фотографии сохранены в правильном порядке! (Всего: {len(photos)})")
        del album_data[m_group_id]

    except Exception as e:
        print(f"[LOG] Ошибка: {e}")
        bot.send_message(chat_id, "❌ Ошибка при сохранении.")


@bot.callback_query_handler(func=lambda call: call.data.startswith('delete_confirm_'))
def delete_confirm(call):
    house_id = call.data.split('_')[2]
    markup = types.InlineKeyboardMarkup()
    btn_yes = types.InlineKeyboardButton("✅ Да, удалить", callback_data=f"delete_yes_{house_id}")
    btn_no = types.InlineKeyboardButton("❌ Нет, оставить", callback_data=f"house_info_{house_id}")
    markup.row(btn_yes, btn_no)

    bot.edit_message_text("⚠️ <b>Вы уверены?</b>\nЭто удалит все данные о домике и его фотографии навсегда!",
                          chat_id=call.message.chat.id, message_id=call.message.message_id,
                          parse_mode='HTML', reply_markup=markup)


@bot.callback_query_handler(func=lambda call: call.data.startswith('delete_yes_'))
def delete_house_final(call):
    house_id = call.data.split('_')[2]
    try:
        # 1. Удаляем из БД
        conn = get_db_connection()
        conn.execute('DELETE FROM houses WHERE id = ?', (house_id,))
        conn.commit()
        conn.close()

        # 2. Удаляем папку с фото
        target_dir = os.path.join(get_img_base(), f'houses/house{house_id}')
        if os.path.exists(target_dir):
            shutil.rmtree(target_dir)

        bot.answer_callback_query(call.id, "Домик успешно удален")
        bot.edit_message_text(f"✅ Домик №{house_id} полностью удален из системы.",
                              chat_id=call.message.chat.id, message_id=call.message.message_id)

        # Показываем обновленный список
        show_houses(call.message)
    except Exception as e:
        bot.send_message(call.message.chat.id, f"❌ Ошибка при удалении: {e}")


# Добавь кнопку в функцию show_houses (в самый низ клавиатуры)
@bot.callback_query_handler(func=lambda call: call.data == "add_house_start")
def add_house_start(call):
    msg = bot.send_message(call.message.chat.id, "Введите название нового домика:", parse_mode='HTML')
    bot.register_next_step_handler(msg, process_add_name)


def process_add_name(message):
    house_data = {'name': message.text}
    msg = bot.send_message(message.chat.id, "Введите цену за ночь:", parse_mode='HTML')
    bot.register_next_step_handler(msg, process_add_price, house_data)


def process_add_price(message, house_data):
    if not message.text.isdigit():
        msg = bot.send_message(message.chat.id, "❌ Ошибка! Введите цену цифрами:")
        bot.register_next_step_handler(msg, process_add_price, house_data)
        return

    house_data['price'] = int(message.text)
    msg = bot.send_message(message.chat.id, "Введите короткое описание:", parse_mode='HTML')
    bot.register_next_step_handler(msg, process_add_short_desc, house_data)


def process_add_short_desc(message, house_data):
    house_data['short_description'] = message.text
    # Финальный шаг — сохранение в базу
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO houses (name, price_per_night, short_description, description, features)
            VALUES (?, ?, ?, ?, ?)
        ''', (house_data['name'], house_data['price'], house_data['short_description'], "Описание скоро будет...",
              "Особенности скоро будут..."))
        new_id = cursor.lastrowid
        conn.commit()
        conn.close()

        # Создаем пустую папку для фото
        os.makedirs(os.path.join(get_img_base(), f'houses/house{new_id}'), exist_ok=True)

        bot.send_message(message.chat.id, f"✅ Домик «{house_data['name']}» создан (ID: {new_id})!\n\n"
                                          f"Теперь выберите его в списке, чтобы добавить полное описание и фотографии.")
        show_houses(message)
    except Exception as e:
        bot.send_message(message.chat.id, f"❌ Ошибка БД: {e}")

# Эту функцию мы будем вызывать из app.py
def notify_admin(msg):
    global chat_ids
    for chat_id in chat_ids:
        bot.send_message(chat_id, msg, parse_mode='HTML')


# Константа для количества элементов на странице /////////////////////////////////////////////////////////////////
ITEMS_PER_PAGE = 6


def get_bookings_markup(page=0):
    cleanup_old_bookings(days=14)
    conn = get_db_connection()
    total_count = conn.execute('SELECT COUNT(*) FROM bookings').fetchone()[0]

    offset = page * ITEMS_PER_PAGE
    bookings = conn.execute(f'''
        SELECT b.*, h.name as house_name 
        FROM bookings b 
        JOIN houses h ON b.house_id = h.id 
        ORDER BY b.check_in ASC 
        LIMIT {ITEMS_PER_PAGE} OFFSET {offset}
    ''').fetchall()
    conn.close()

    if not bookings:
        text = "Бронирований пока нет."
        markup = types.InlineKeyboardMarkup(row_width=1)
        markup.add(types.InlineKeyboardButton("➕ Добавить бронь", callback_data="add_booking_start"))
        return text, markup

    text = f"📋 <b>Список броней (Стр. {page + 1}):</b>\n\n"
    markup = types.InlineKeyboardMarkup(row_width=3)  # Делаем кнопки по 3 в ряд

    # Список кнопок для выбора конкретной брони
    detail_buttons = []

    for b in bookings:
        text += f"🆔 <b>Бронь №{b['id']}</b> — {b['house_name']}\n"
        text += f"📅 {fmt_date(b['check_in'])} - {fmt_date(b['check_out'])}\n\n"

        # Создаем кнопку для каждой брони
        detail_buttons.append(types.InlineKeyboardButton(
            text=f"№{b['id']}",
            callback_data=f"detail_{b['id']}_{page}"  # Сохраняем ID и страницу, чтобы вернуться
        ))

    # Добавляем кнопки с номерами (по 3 в ряд)
    markup.add(*detail_buttons)

    # Кнопки навигации (Вперед/Назад)
    nav_buttons = []
    if page > 0:
        nav_buttons.append(types.InlineKeyboardButton("⬅️ Назад", callback_data=f"page_{page - 1}"))
    if offset + ITEMS_PER_PAGE < total_count:
        nav_buttons.append(types.InlineKeyboardButton("Вперед ➡️", callback_data=f"page_{page + 1}"))

    if nav_buttons:
        markup.row(*nav_buttons)

    # Кнопка добавления брони вручную
    markup.add(types.InlineKeyboardButton("➕ Добавить бронь", callback_data="add_booking_start"))

    return text, markup

# Изменяем декоратор, чтобы он ловил нажатие на конкретную бронь (например, "detail_5")
@bot.callback_query_handler(func=lambda call: call.data.startswith('detail_'))
def callback_detail_booking(call):
    # Достаем ID из строки "detail_12" -> 12
    booking_id = int(call.data.split('_')[1])

    # Теперь вызываем функцию, передавая ей этот ID
    show_detail_booking(call, booking_id)


def show_detail_booking(call, booking_id):
    try:
        bot.answer_callback_query(call.id)
    except Exception:
        pass

    conn = get_db_connection()
    try:
        booking = conn.execute('''
            SELECT b.*, COALESCE(h.name, 'Домик #' || b.house_id) as house_name
            FROM bookings b
            LEFT JOIN houses h ON b.house_id = h.id
            WHERE b.id = ?
        ''', (booking_id,)).fetchone()

        if not booking:
            bot.send_message(call.message.chat.id, f"Бронь №{booking_id} не найдена.")
            return

        services_ids_str = booking['services']
        readable_services = ""

        if services_ids_str:
            services_data = conn.execute('SELECT id, name FROM services').fetchall()
            services_lookup = {service['id']: service['name'] for service in services_data}
            try:
                selected_ids = [int(s_id) for s_id in services_ids_str.split(',') if s_id.strip().isdigit()]
                names_list = [services_lookup[s_id] for s_id in selected_ids if s_id in services_lookup]
                if names_list:
                    readable_services = " + " + " + ".join(names_list)
                elif not selected_ids:
                    readable_services = f" + {services_ids_str}"
            except Exception:
                readable_services = f" + {services_ids_str}"
    finally:
        conn.close()

    full_title = f"{booking['house_name']}{readable_services}"
    text = (
        f"<b>📍 Детали бронирования №{booking['id']}</b>\n\n"
        f"🏠 <b>Услуги:</b> {full_title}\n"
        f"<b>Общая цена:</b> {booking['total_price']} руб\n"
        f"👤 <b>Гость:</b> {booking['client_name']}\n"
        f"📞 <b>Телефон:</b> <code>+7 {booking['client_phone']}</code>\n"
        f"📅 <b>Заезд:</b> {fmt_date(booking['check_in'])}\n"
        f"🚪 <b>Выезд:</b> {fmt_date(booking['check_out'])}\n"
    )

    markup = types.InlineKeyboardMarkup()
    btn_delete = types.InlineKeyboardButton("🗑 Удалить бронь", callback_data=f"delete_{booking['id']}")
    btn_back = types.InlineKeyboardButton("⬅️ Назад к списку", callback_data="page_0")
    markup.add(btn_delete)
    markup.add(btn_back)

    try:
        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text=text,
            parse_mode='HTML',
            reply_markup=markup
        )
    except Exception as e:
        print(f"[BOOKING] edit_message_text не удался для booking_id={booking_id}: {e}")
        bot.send_message(
            chat_id=call.message.chat.id,
            text=text,
            parse_mode='HTML',
            reply_markup=markup
        )


@bot.callback_query_handler(func=lambda call: call.data.startswith('delete_'))
def confirm_delete(call):
    booking_id = call.data.split('_')[1]

    markup = types.InlineKeyboardMarkup()
    # Передаем ID брони в callback_data для финального удаления
    yes_btn = types.InlineKeyboardButton("✅ Да, удалить", callback_data=f"conf_del_{booking_id}")
    # Кнопка отмены просто вернет нас к деталям этой же брони
    no_btn = types.InlineKeyboardButton("❌ Отмена", callback_data=f"detail_{booking_id}_0")

    markup.add(yes_btn, no_btn)

    bot.edit_message_text(
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        text=f"⚠️ <b>Вы уверены, что хотите удалить бронь №{booking_id}?</b>\nЭто действие нельзя будет отменить.",
        parse_mode='HTML',
        reply_markup=markup
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith('conf_del_'))
def final_delete(call):
    booking_id = call.data.split('_')[2]

    conn = get_db_connection()
    try:
        conn.execute('DELETE FROM bookings WHERE id = ?', (booking_id,))
        conn.commit()
        conn.close()

        # Показываем всплывающее уведомление в Telegram
        bot.answer_callback_query(call.id, "Бронирование удалено")

        # Возвращаемся к общему списку (на первую страницу)
        text, markup = get_bookings_markup(page=0)
        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text="✅ <b>Бронирование успешно удалено.</b>\n\n" + text,
            parse_mode='HTML',
            reply_markup=markup
        )
    except Exception as e:
        bot.send_message(call.message.chat.id, f"Ошибка при удалении: {e}")

# Обработка основной кнопки "📋 Все бронирования"
@bot.message_handler(func=lambda message: message.text == "📋 Все бронирования")
def show_bookings(message):
    text, markup = get_bookings_markup(page=0)
    bot.send_message(message.chat.id, text, parse_mode='HTML', reply_markup=markup)


# Обработка нажатий на инлайн-кнопки (Callback)
@bot.callback_query_handler(func=lambda call: call.data.startswith('page_'))
def callback_page(call):
    # Достаем номер страницы из callback_data (например, из "page_1" достаем 1)
    page = int(call.data.split('_')[1])
    text, markup = get_bookings_markup(page=page)

    # Редактируем текущее сообщение вместо отправки нового
    try:
        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text=text,
            parse_mode='HTML',
            reply_markup=markup
        )
    except Exception as e:
        if "message is not modified" not in str(e).lower():
            print(f"[BOOKINGS] Ошибка пагинации (page={page}): {e}")


@bot.callback_query_handler(func=lambda call: call.data == "add_booking_start")
def add_booking_start(call):
    conn = get_db_connection()
    houses = conn.execute('SELECT id, name FROM houses').fetchall()
    conn.close()

    markup = types.InlineKeyboardMarkup()
    for h in houses:
        markup.add(types.InlineKeyboardButton(h['name'], callback_data=f"add_book_house_{h['id']}"))
    markup.add(types.InlineKeyboardButton("❌ Отмена", callback_data="page_0"))

    bot.edit_message_text(
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        text="<b>Выберите домик:</b>",
        parse_mode='HTML',
        reply_markup=markup
    )


def _cancel_markup():
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton("❌ Отменить", callback_data="cancel_add_booking"))
    return markup


@bot.callback_query_handler(func=lambda call: call.data == "cancel_add_booking")
def cancel_add_booking(call):
    bot.clear_step_handler_by_chat_id(call.message.chat.id)
    bot.edit_message_text(
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        text="❌ Добавление брони отменено.",
        reply_markup=None
    )
    show_bookings(call.message)


@bot.callback_query_handler(func=lambda call: call.data.startswith("add_book_house_"))
def add_booking_house_selected(call):
    house_id = call.data.split('_')[3]
    msg = bot.send_message(call.message.chat.id, "Введите <b>имя гостя</b>:", parse_mode='HTML', reply_markup=_cancel_markup())
    bot.register_next_step_handler(msg, add_booking_get_name, house_id)


def add_booking_get_name(message, house_id):
    name = message.text.strip()
    msg = bot.send_message(message.chat.id, "Введите <b>телефон</b> гостя:", parse_mode='HTML', reply_markup=_cancel_markup())
    bot.register_next_step_handler(msg, add_booking_get_phone, house_id, name)


def add_booking_get_phone(message, house_id, name):
    phone = message.text.strip()
    msg = bot.send_message(message.chat.id, "Введите <b>дату заезда</b> в формате ДД.ММ.ГГГГ:", parse_mode='HTML', reply_markup=_cancel_markup())
    bot.register_next_step_handler(msg, add_booking_get_checkin, house_id, name, phone)


def add_booking_get_checkin(message, house_id, name, phone):
    try:
        from datetime import datetime
        check_in = datetime.strptime(message.text.strip(), '%d.%m.%Y').strftime('%Y-%m-%d')
    except ValueError:
        msg = bot.send_message(message.chat.id, "❌ Неверный формат. Введите дату заезда как ДД.ММ.ГГГГ:", reply_markup=_cancel_markup())
        bot.register_next_step_handler(msg, add_booking_get_checkin, house_id, name, phone)
        return
    msg = bot.send_message(message.chat.id, "Введите <b>дату выезда</b> в формате ДД.ММ.ГГГГ:", parse_mode='HTML', reply_markup=_cancel_markup())
    bot.register_next_step_handler(msg, add_booking_get_checkout, house_id, name, phone, check_in)


def add_booking_get_checkout(message, house_id, name, phone, check_in):
    try:
        from datetime import datetime
        check_out = datetime.strptime(message.text.strip(), '%d.%m.%Y').strftime('%Y-%m-%d')
    except ValueError:
        msg = bot.send_message(message.chat.id, "❌ Неверный формат. Введите дату выезда как ДД.ММ.ГГГГ:", reply_markup=_cancel_markup())
        bot.register_next_step_handler(msg, add_booking_get_checkout, house_id, name, phone, check_in)
        return
    msg = bot.send_message(message.chat.id, "Введите <b>сумму</b> брони (только число):", parse_mode='HTML', reply_markup=_cancel_markup())
    bot.register_next_step_handler(msg, add_booking_get_price, house_id, name, phone, check_in, check_out)


def add_booking_get_price(message, house_id, name, phone, check_in, check_out):
    if not message.text.strip().isdigit():
        msg = bot.send_message(message.chat.id, "❌ Введите сумму цифрами:", reply_markup=_cancel_markup())
        bot.register_next_step_handler(msg, add_booking_get_price, house_id, name, phone, check_in, check_out)
        return
    total_price = int(message.text.strip())

    try:
        conn = get_db_connection()
        conn.execute('''
            INSERT INTO bookings (house_id, client_name, client_phone, check_in, check_out, services, total_price)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (house_id, name, phone, check_in, check_out, '', total_price))
        conn.commit()
        conn.close()

        bot.send_message(
            message.chat.id,
            f"✅ <b>Бронь добавлена!</b>\n\n"
            f"👤 {name}\n📞 {phone}\n"
            f"📅 {fmt_date(check_in)} → {fmt_date(check_out)}\n"
            f"💰 {total_price} ₽",
            parse_mode='HTML'
        )
        show_bookings(message)
    except Exception as e:
        bot.send_message(message.chat.id, f"❌ Ошибка при сохранении: {e}")


def show_holidays(message):
    from datetime import date
    today = date.today().strftime('%Y-%m-%d')
    holidays = load_holidays()
    # Удаляем прошедшие даты
    cleaned = [d for d in holidays if d >= today]
    if len(cleaned) != len(holidays):
        save_holidays(cleaned)
        holidays = cleaned
    markup = types.InlineKeyboardMarkup()

    if holidays:
        text = "🎉 <b>Праздничные дни</b> (надбавка +2000 ₽):\n\n"
        for d in sorted(holidays):
            text += f"• {fmt_date(d)}\n"
            markup.add(types.InlineKeyboardButton(f"🗑 {fmt_date(d)}", callback_data=f"del_holiday_{d}"))
    else:
        text = "🎉 <b>Праздничные дни</b>\n\nСписок пуст."

    markup.add(types.InlineKeyboardButton("➕ Добавить дату", callback_data="add_holiday"))
    bot.send_message(message.chat.id, text, parse_mode='HTML', reply_markup=markup)


@bot.callback_query_handler(func=lambda call: call.data == "add_holiday")
def add_holiday_start(call):
    msg = bot.send_message(call.message.chat.id,
                           "Введите дату праздника в формате <b>ДД.ММ.ГГГГ</b>:",
                           parse_mode='HTML', reply_markup=_cancel_markup())
    bot.register_next_step_handler(msg, add_holiday_save)


def add_holiday_save(message):
    try:
        from datetime import datetime
        date_iso = datetime.strptime(message.text.strip(), '%d.%m.%Y').strftime('%Y-%m-%d')
    except ValueError:
        msg = bot.send_message(message.chat.id, "❌ Неверный формат. Введите дату как ДД.ММ.ГГГГ:",
                               reply_markup=_cancel_markup())
        bot.register_next_step_handler(msg, add_holiday_save)
        return

    holidays = load_holidays()
    if date_iso not in holidays:
        holidays.append(date_iso)
        save_holidays(holidays)
        bot.send_message(message.chat.id, f"✅ Дата {fmt_date(date_iso)} добавлена как праздничная.")
    else:
        bot.send_message(message.chat.id, f"Дата {fmt_date(date_iso)} уже в списке.")
    show_holidays(message)


@bot.callback_query_handler(func=lambda call: call.data.startswith("del_holiday_"))
def del_holiday(call):
    date_iso = call.data[len("del_holiday_"):]
    holidays = load_holidays()
    if date_iso in holidays:
        holidays.remove(date_iso)
        save_holidays(holidays)
        bot.answer_callback_query(call.id, f"Удалено: {fmt_date(date_iso)}")
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass
    show_holidays(call.message)

bot.remove_webhook()
def run_bot():
    import time
    from telebot import apihelper

    apihelper.READ_TIMEOUT = 35
    apihelper.CONNECT_TIMEOUT = 15
    backoff = 5

    while True:
        try:
            print("--- [BOT] Запуск polling ---")
            bot.infinity_polling(
                timeout=30,
                long_polling_timeout=25,
                skip_pending=False
            )
            backoff = 5
        except Exception as e:
            print(f"--- [BOT] Ошибка: {e} --- Перезапуск через {backoff} сек...")
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)


# if __name__ == "__main__":
#     print("Бот запущен...")
#     bot.polling(none_stop=True)
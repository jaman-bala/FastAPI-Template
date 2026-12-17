import phonenumbers

# Сам номер в текст не входит: сообщение попадает в ответ 422 и в логи
INVALID_PHONE_MESSAGE = "Invalid phone number, use international format: +<country><number>"


def normalize_phone(value: str) -> str:
    """Номер в международном формате (с "+") -> E.164."""
    try:
        number = phonenumbers.parse(value, None)
    except phonenumbers.NumberParseException:
        raise ValueError(INVALID_PHONE_MESSAGE) from None
    # is_possible, а не is_valid: метаданные библиотеки отстают от новых диапазонов операторов
    if not phonenumbers.is_possible_number(number):
        raise ValueError(INVALID_PHONE_MESSAGE)
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def mask_phone(phone: str) -> str:
    """Для логов: "+996700000001" -> "+996*******01"."""
    return phone[:4] + "*" * max(len(phone) - 6, 0) + phone[-2:]

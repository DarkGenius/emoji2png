#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import sys
import os
import site
import skia
try:
    from skia import textlayout  # может отсутствовать в некоторых сборках skia-python
except Exception:
    textlayout = None

try:
    import regex as re  # корректная работа с графемами, ZWJ и т.п.
except ImportError:
    import re

def make_unicode_provider():
    """
    Возвращает Unicode-провайдер для Paragraph API, учитывая различия версий skia-python.
    В более новых версиях используется skia.Unicode.Make(), в старых — skia.ICU.Make().
    Если провайдер недоступен, возвращает None (ParagraphBuilder справится по умолчанию).
    """
    # Подготовим возможные расположения icudtl.dat
    possible_paths = []
    env_path = os.environ.get("SKIA_ICU_DATA_PATH")
    if env_path:
        possible_paths.append(env_path)
    # рядом с модулем skia
    skia_dir = os.path.dirname(getattr(skia, "__file__", ""))
    if skia_dir:
        possible_paths.append(os.path.join(skia_dir, "icudtl.dat"))
        # на уровень выше (site-packages)
        possible_paths.append(os.path.join(os.path.dirname(skia_dir), "icudtl.dat"))
    # стандартные site-packages
    try:
        for sp in site.getsitepackages():
            possible_paths.append(os.path.join(sp, "icudtl.dat"))
    except Exception:
        pass
    # текущая рабочая директория
    possible_paths.append(os.path.join(os.getcwd(), "icudtl.dat"))

    for attr in ("Unicode", "ICU"):
        provider_cls = getattr(skia, attr, None)
        if provider_cls is None:
            continue
        # Сначала пробуем стандартный Make
        if hasattr(provider_cls, "Make"):
            try:
                prov = provider_cls.Make()
                if prov is not None:
                    return prov
            except Exception:
                pass
        # Затем — ICU_Make
        if hasattr(provider_cls, "ICU_Make"):
            try:
                prov = provider_cls.ICU_Make()
                if prov is not None:
                    return prov
            except Exception:
                pass
        # Затем — возможный резервный MakeEmpty
        if hasattr(provider_cls, "MakeEmpty"):
            try:
                prov = provider_cls.MakeEmpty()
                if prov is not None:
                    return prov
            except Exception:
                pass
        # И наконец — MakeFromFile с перебором путей к icudtl.dat
        if hasattr(provider_cls, "MakeFromFile"):
            for p in possible_paths:
                try:
                    if p and os.path.isfile(p):
                        prov = provider_cls.MakeFromFile(p)
                        if prov is not None:
                            return prov
                except Exception:
                    continue
    return None

def first_grapheme_cluster(text: str) -> str:
    # Берём первый графемный кластер, чтобы не "резать" эмоджи с модификаторами
    m = re.match(r'\X', text)
    return m.group(0) if m else text[:1]

def _is_ignorable_for_glyph_check(ch: str) -> bool:
    """Символы, которые не должны ломать выбор шрифта при проверке наличия глифов.
    Включаем Variation Selectors (FE00–FE0F) и ZWJ/ZWSP.
    """
    cp = ord(ch)
    if 0xFE00 <= cp <= 0xFE0F:  # Variation Selectors
        return True
    if cp in (0x200D, 0x200B):  # ZWJ, ZWSP
        return True
    return False

def select_typeface_for_text(fm: skia.FontMgr, families: list[str], text: str) -> skia.Typeface | None:
    """
    Пытается подобрать Typeface, который сможет отрисовать все символы строки.
    1) Сначала пробуем указанные семейства.
    2) Затем используем matchFamilyStyleCharacter по первому символу.
    """
    def family_typeface_ok(family: str) -> skia.Typeface | None:
        tf = fm.matchFamilyStyle(family, skia.FontStyle.Normal())
        if not tf:
            return None
        font = skia.Font(tf)
        for ch in text:
            if _is_ignorable_for_glyph_check(ch):
                continue
            # Проверяем наличие глифа для каждого unicode-кода (упрощённо)
            if font.unicharToGlyph(ord(ch)) == 0:
                return None
        return tf

    for fam in families:
        tf = family_typeface_ok(fam)
        if tf:
            return tf

    # Фоллбек: подбираем по первому символу (упростим для одиночных эмоджи)
    if text:
        base_chars = [c for c in text if not _is_ignorable_for_glyph_check(c)]
        base_char = base_chars[0] if base_chars else text[0]
        try:
            tf = fm.matchFamilyStyleCharacter("", skia.FontStyle.Normal(), [], ord(base_char))
            if tf:
                return tf
        except Exception:
            pass
    return None

def ensure_output_dir(path: str) -> None:
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.exists(d):
        os.makedirs(d, exist_ok=True)

def render_emoji_png(
    text: str,
    out_path: str,
    size: int = 64,
    padding: int = 0,
    family_hint: str | None = None,
    bg_transparent: bool = True,
    offset_x: int = 0,
    offset_y: int = 0
) -> None:
    """
    Рендерит строку (обычно 1 эмоджи) в PNG.
    family_hint — подсказка по семейству: 'Apple Color Emoji', 'Segoe UI Emoji', 'Noto Color Emoji', ...
    offset_x — смещение символа по оси X в пикселях (положительное значение — вправо)
    offset_y — смещение символа по оси Y в пикселях (положительное значение — вниз)
    """
    # 1) Подготовим менеджер шрифтов и список семейств
    fm = skia.FontMgr.RefDefault()

    families = []
    if family_hint:
        families.append(family_hint)

    # разумные дефолты по платформам
    if sys.platform.startswith('win'):
        families += ['Segoe UI Emoji', 'Segoe UI Symbol']
    elif sys.platform == 'darwin':
        families += ['Apple Color Emoji']
    else:
        families += ['Noto Color Emoji', 'EmojiOne Color', 'Twitter Color Emoji']

    # всегда оставим общеcистемные как fallback
    families += ['Arial', 'Sans', 'Helvetica', 'Liberation Sans']

    use_paragraph = textlayout is not None

    # Берём первый графемный кластер, чтобы не сломать ZWJ-последовательность
    # Также убираем пробелы перед извлечением графемы
    text = text.strip()
    grapheme = first_grapheme_cluster(text)

    # Используем больший начальный размер для более точного рендеринга
    # и последующего масштабирования до нужного размера
    # Для маленьких размеров используем больший множитель
    multiplier = 4 if size <= 32 else 2
    initial_font_size = float(size * multiplier)

    logical_width = 0.0
    logical_height = 0.0
    content_width = 0.0
    content_height = 0.0

    if use_paragraph:
        # Paragraph API (если в сборке присутствует textlayout)
        para_style = textlayout.ParagraphStyle()
        para_style.setTextAlign(textlayout.TextAlign.kCenter)

        txt_style = textlayout.TextStyle()
        txt_style.setFontFamilies(families)
        txt_style.setFontSize(initial_font_size)
        txt_style.setColor(skia.ColorBLACK)

        fc = textlayout.FontCollection()
        fc.setDefaultFontManager(fm, families[0] if families else "")

        unicode_provider = make_unicode_provider()
        if unicode_provider is None:
            use_paragraph = False
        else:
            builder = textlayout.ParagraphBuilder(para_style, fc, unicode_provider)
            builder.pushStyle(txt_style)
            builder.addText(grapheme)
            builder.pop()
            paragraph = builder.Build()
            paragraph.layout(initial_font_size * 2)
            logical_width = float(paragraph.MaxIntrinsicWidth)
            paragraph.layout(logical_width)
            logical_height = float(paragraph.Height)
            content_width = logical_width
            content_height = logical_height

    if not use_paragraph:
        # Fallback: рисуем строку выбранным Typeface
        tf = select_typeface_for_text(fm, families, grapheme)
        if tf is None:
            raise RuntimeError("Не найден подходящий шрифт для эмоджи. Попробуйте указать --family.")

        font = skia.Font(tf, initial_font_size)
        paint = skia.Paint(AntiAlias=True, Color=skia.ColorBLACK)
        # Строим TextBlob и берём его границы — это наиболее надёжный способ получить бокс
        blob = skia.TextBlob.MakeFromString(grapheme, font)
        bounds = blob.bounds()
        bounds_left = float(bounds.left())
        bounds_top = float(bounds.top())
        visual_width = float(bounds.width())
        visual_height = float(bounds.height())
        # Размеры по метрикам (надёжнее для вычисления целевого масштаба)
        fmtr = font.getMetrics()
        top = float(getattr(fmtr, "fTop", getattr(fmtr, "fAscent", -initial_font_size)))
        bottom = float(getattr(fmtr, "fBottom", getattr(fmtr, "fDescent", initial_font_size)))
        metrics_height = float(bottom - top)
        if metrics_height <= 0:
            metrics_height = visual_height
        try:
            advance_width = float(font.measureText(grapheme.encode('utf-8'), skia.TextEncoding.kUTF8))
        except Exception:
            advance_width = 0.0
        if advance_width <= 0:
            advance_width = visual_width
        logical_width = max(advance_width, visual_width)
        logical_height = max(metrics_height, visual_height)
        content_width = visual_width
        content_height = visual_height

    # 3) Фиксируем итоговый размер изображения: квадрат size x size + padding
    target_w = float(size)
    target_h = float(size)
    # Масштаб: используем min для корректного вписывания в квадрат
    # При этом увеличенный initial_font_size обеспечит хорошее заполнение
    if logical_width > 0 and logical_height > 0:
        scale_candidate = min(target_w / logical_width, target_h / logical_height)
        scale = float(scale_candidate)
    else:
        scale = 1.0

    canvas_w = int(round(size)) + padding * 2
    canvas_h = int(round(size)) + padding * 2

    surface = skia.Surface(canvas_w, canvas_h)
    canvas = surface.getCanvas()
    canvas.clear(skia.ColorTRANSPARENT if bg_transparent else skia.ColorWHITE)

    # 4) Рисуем
    if use_paragraph and unicode_provider is not None:
        # Центрируем и масштабируем Paragraph
        draw_x = padding + (target_w - content_width * scale) / 2.0 + offset_x
        draw_y = padding + (target_h - content_height * scale) / 2.0 + offset_y
        canvas.save()
        canvas.translate(draw_x, draw_y)
        canvas.scale(scale, scale)
        paragraph.paint(canvas, 0, 0)
        canvas.restore()
    else:
        # Центрируем и масштабируем blob по его bounds
        draw_x = padding + (target_w - content_width * scale) / 2.0 + offset_x
        draw_y = padding + (target_h - content_height * scale) / 2.0 + offset_y
        canvas.save()
        canvas.translate(draw_x, draw_y)
        canvas.scale(scale, scale)
        # Если доступно color glyph rendering
        try:
            canvas.drawGlyphs = getattr(canvas, 'drawGlyphs')  # no-op, for introspection
            canvas.drawTextBlob(blob, -bounds_left, -bounds_top, paint)
        except Exception:
            canvas.drawTextBlob(blob, -bounds_left, -bounds_top, paint)
        canvas.restore()

    # 5) Сохраняем PNG
    ensure_output_dir(out_path)
    image = surface.makeImageSnapshot()
    data = image.encodeToData()  # PNG по умолчанию
    with open(out_path, 'wb') as f:
        f.write(bytes(data))

def main():
    ap = argparse.ArgumentParser(
        description="Рендер цветного эмоджи в PNG (прозрачный фон) через skia-python."
    )
    ap.add_argument("emoji", help="Эмоджи или строка (будет взят первый графемный кластер). Пример: 🟢")
    ap.add_argument("-o", "--out", default="emoji.png", help="Путь к выходному PNG (по умолчанию emoji.png)")
    ap.add_argument("-s", "--size", type=int, default=64, help="Кегль/номинальный размер эмоджи в px (по умолчанию 64)")
    ap.add_argument("-p", "--padding", type=int, default=0, help="Отступы вокруг эмоджи в px (по умолчанию 0)")
    ap.add_argument("-ox", "--offset-x", type=int, default=0, dest="offset_x", help="Смещение по оси X в px (по умолчанию 0)")
    ap.add_argument("-oy", "--offset-y", type=int, default=0, dest="offset_y", help="Смещение по оси Y в px (по умолчанию 0)")
    ap.add_argument("--family", default=None, help="Подсказка по шрифту (например, 'Noto Color Emoji')")
    ap.add_argument("--opaque", action="store_true", help="Белый фон вместо прозрачного")

    args = ap.parse_args()
    render_emoji_png(
        text=args.emoji,
        out_path=args.out,
        size=args.size,
        padding=args.padding,
        family_hint=args.family,
        bg_transparent=not args.opaque,
        offset_x=args.offset_x,
        offset_y=args.offset_y
    )
    print(f"Saved: {args.out}")

if __name__ == "__main__":
    main()

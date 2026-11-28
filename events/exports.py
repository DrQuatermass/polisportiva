"""Export Excel delle iscrizioni di un evento.

Il file ha più fogli, pensati come "viste" per chi organizza:
- Riepilogo: per ogni lezione/voce quanti iscritti, quanti da verificare, posti liberi.
- Iscrizioni: una riga per iscrizione, con una colonna ✓ per ogni lezione
  (si filtra e si ordina come si vuole).
- Un foglio per ogni lezione: l'elenco dei partecipanti da stampare.
"""
import re
from io import BytesIO

from django.utils import timezone
from django.utils.formats import date_format
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .models import CONFIRMED_STATUSES

PAID_STATUSES = ('free', 'completed')
TO_CHECK_STATUSES = ('review', 'transfer', 'transfer_review')
STATUS_ORDER = {s: i for i, s in enumerate(
    ['completed', 'free', 'review', 'transfer_review', 'transfer', 'pending', 'failed', 'cancelled']
)}

HEADER_FONT = Font(bold=True, color='FFFFFF')
HEADER_FILL = PatternFill('solid', fgColor='DC2626')
TITLE_FONT = Font(bold=True, size=14)
MUTED_FONT = Font(italic=True, color='6B7280')
EURO_FORMAT = '€ #,##0.00'
DATE_FORMAT = 'DD/MM/YYYY HH:MM'
CHECK = '✓'


def _local(dt):
    return timezone.localtime(dt).replace(tzinfo=None) if dt else None


def _option_label(option):
    if option.date and not option.is_extra:
        return f'{timezone.localtime(option.date):%d/%m} {option.title}'
    return option.title


def _sheet_title(text, used):
    """Nome foglio valido per Excel (max 31 caratteri, niente []:*?/\\), univoco."""
    base = re.sub(r'[\[\]:*?/\\]', '-', text).strip()[:31] or 'Foglio'
    title, n = base, 2
    while title.lower() in used:
        suffix = f' ({n})'
        title, n = base[:31 - len(suffix)] + suffix, n + 1
    used.add(title.lower())
    return title


def _payment_method(reg):
    if reg.transfer_code:
        return 'Bonifico'
    if reg.paypal_order_id:
        return 'PayPal'
    if reg.payment_status == 'free':
        return 'Gratuito'
    return ''


def _write_table(ws, start_row, headers, rows, money_cols=(), date_cols=()):
    """Intestazione colorata, filtri, riquadri bloccati e larghezze colonne."""
    for col, header in enumerate(headers, 1):
        cell = ws.cell(row=start_row, column=col, value=header)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(vertical='center', wrap_text=True)
    for r, row in enumerate(rows, start_row + 1):
        for col, value in enumerate(row, 1):
            cell = ws.cell(row=r, column=col, value=value)
            if col - 1 in money_cols:
                cell.number_format = EURO_FORMAT
            elif col - 1 in date_cols:
                cell.number_format = DATE_FORMAT
            elif value == CHECK:
                cell.alignment = Alignment(horizontal='center')
    last_row = start_row + max(len(rows), 1)
    ws.auto_filter.ref = f'A{start_row}:{get_column_letter(len(headers))}{last_row}'
    ws.freeze_panes = ws.cell(row=start_row + 1, column=1)
    for col, header in enumerate(headers, 1):
        values = [str(header)] + [str(row[col - 1]) for row in rows if row[col - 1] is not None]
        width = min(max(len(v) for v in values) + 2, 45)
        ws.column_dimensions[get_column_letter(col)].width = max(width, 6)


def build_event_workbook(event):
    registrations = list(
        event.registrations.prefetch_related('options', 'answers__field')
    )
    registrations.sort(key=lambda r: (STATUS_ORDER.get(r.payment_status, 99), r.submitted_at))
    options = list(event.options.all())
    lessons = [o for o in options if not o.is_extra]
    extras = [o for o in options if o.is_extra]

    # Colonne delle risposte: prima i campi attuali del modulo (in ordine),
    # poi eventuali campi rimossi che hanno ancora risposte salvate.
    labels = [f.label for f in event.fields.all() if f.field_type != 'file']
    file_labels = [f.label for f in event.fields.all() if f.field_type == 'file']
    answers = {}
    for reg in registrations:
        row = {}
        for a in reg.answers.all():
            label = a.field.label if a.field else '(campo rimosso)'
            if a.file:
                row[label] = 'sì (vedi admin)'
                if label not in file_labels and label not in labels:
                    file_labels.append(label)
            else:
                row[label] = a.value
                if label not in labels and label not in file_labels:
                    labels.append(label)
        answers[reg.pk] = row
    answer_labels = labels + file_labels

    chosen = {reg.pk: {o.pk for o in reg.options.all()} for reg in registrations}

    wb = Workbook()
    used_titles = set()

    # --- Riepilogo ---
    ws = wb.active
    ws.title = _sheet_title('Riepilogo', used_titles)
    ws['A1'] = event.title
    ws['A1'].font = TITLE_FONT
    ws['A2'] = (f'Esportato il {timezone.localtime():%d/%m/%Y %H:%M}. '
                '"Confermati" = pagati o gratuiti; "Da verificare" = PayPal in verifica '
                'o bonifico non ancora confermato (il posto è comunque tenuto).')
    ws['A2'].font = MUTED_FONT
    seat = [r for r in registrations if r.payment_status in CONFIRMED_STATUSES]
    if options:
        headers = ['Voce', 'Data', 'Prezzo', 'Posti max', 'Confermati', 'Da verificare',
                   'Totale iscritti', 'Posti liberi']
        rows = []
        for o in options:
            regs = [r for r in seat if o.pk in chosen[r.pk]]
            confirmed = sum(1 for r in regs if r.payment_status in PAID_STATUSES)
            free_places = (o.max_participants - len(regs)) if o.max_participants is not None else None
            rows.append([
                o.title + (' (extra)' if o.is_extra else ''),
                _local(o.date) if not o.is_extra else None,
                o.price, o.max_participants, confirmed, len(regs) - confirmed, len(regs),
                free_places if free_places is None else max(free_places, 0),
            ])
        _write_table(ws, 4, headers, rows, money_cols=(2,), date_cols=(1,))
        next_row = 6 + len(rows)
    else:
        next_row = 4
    totals = [
        ('Iscrizioni valide (posto tenuto)', len(seat)),
        ('di cui confermate', sum(1 for r in seat if r.payment_status in PAID_STATUSES)),
        ('Incassato (confermati)', sum(r.amount_paid for r in seat if r.payment_status in PAID_STATUSES)),
        ('Da incassare/verificare', sum(r.amount_paid for r in seat if r.payment_status in TO_CHECK_STATUSES)),
        ('Iscrizioni non concluse o annullate', len(registrations) - len(seat)),
    ]
    for i, (label, value) in enumerate(totals):
        ws.cell(row=next_row + i, column=1, value=label).font = Font(bold=True)
        cell = ws.cell(row=next_row + i, column=2, value=value)
        if 'ncass' in label:
            cell.number_format = EURO_FORMAT
    ws.column_dimensions['A'].width = max(ws.column_dimensions['A'].width or 0, 36)

    # --- Tutte le iscrizioni ---
    ws = wb.create_sheet(_sheet_title('Iscrizioni', used_titles))
    headers = (answer_labels + ['Email'] + [_option_label(o) for o in options]
               + ['Stato pagamento', 'Importo', 'Metodo', 'Codice bonifico', 'Data iscrizione'])
    n_ans, n_opt = len(answer_labels), len(options)
    rows = []
    for reg in registrations:
        rows.append(
            [answers[reg.pk].get(label, '') for label in answer_labels]
            + [reg.email]
            + [CHECK if o.pk in chosen[reg.pk] else '' for o in options]
            + [reg.get_payment_status_display(), reg.amount_paid, _payment_method(reg),
               reg.transfer_code, _local(reg.submitted_at)]
        )
    base = n_ans + 1 + n_opt
    _write_table(ws, 1, headers, rows, money_cols=(base + 1,), date_cols=(base + 4,))

    # --- Un foglio per ogni lezione (solo chi ha il posto) ---
    for lesson in lessons:
        title = f'{timezone.localtime(lesson.date):%d-%m} {lesson.title}' if lesson.date else lesson.title
        ws = wb.create_sheet(_sheet_title(title, used_titles))
        regs = [r for r in seat if lesson.pk in chosen[r.pk]]
        # Ordine alfabetico (prima colonna del modulo, di solito il nome): comodo per l'appello.
        first = answer_labels[0] if answer_labels else None
        regs.sort(key=lambda r: ((answers[r.pk].get(first) or r.email) if first else r.email).lower())
        when = date_format(timezone.localtime(lesson.date), r'l d/m/Y \o\r\e H:i') if lesson.date else ''
        ws['A1'] = f'{lesson.title} – {when}'.strip(' –')
        ws['A1'].font = TITLE_FONT
        places = f' su {lesson.max_participants} posti' if lesson.max_participants else ''
        ws['A2'] = f'{len(regs)} iscritti{places}'
        ws['A2'].font = MUTED_FONT
        lesson_headers = (answer_labels + ['Email'] + [o.title for o in extras]
                          + ['Pagamento', 'Note'])
        lesson_rows = [
            [answers[r.pk].get(label, '') for label in answer_labels]
            + [r.email]
            + [CHECK if o.pk in chosen[r.pk] else '' for o in extras]
            + [r.get_payment_status_display(), '']
            for r in regs
        ]
        _write_table(ws, 4, lesson_headers, lesson_rows)
        ws.column_dimensions[get_column_letter(len(lesson_headers))].width = 30
        ws.page_setup.orientation = 'landscape'
        ws.page_setup.fitToWidth = 1
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToHeight = 0
        ws.print_title_rows = '4:4'

    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def workbook_filename(event):
    return f'iscrizioni-{event.slug}-{timezone.localtime():%Y%m%d}.xlsx'

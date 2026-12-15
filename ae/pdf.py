"""Tages-PDF aller Scheine und Kopie auf die Backup-SSD."""

from datetime import datetime
import os
import threading
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.enums import TA_LEFT, TA_CENTER
from reportlab.lib.units import cm

from ae import core
from ae.core import app
from ae.models import Arbeitsschein
from ae.backup import cleanup_old_files, sicherung_lock, alte_tmp_entfernen, auf_ssd_kopieren


def pdf_safe(value):
    text = '-' if value is None or value == '' else str(value)
    return (
        text.encode('latin-1', 'replace').decode('latin-1')
        .replace('&', '&amp;')
        .replace('<', '&lt;')
        .replace('>', '&gt;')
    )


def cleanup_old_pdfs(folder):
    cleanup_old_files(folder, 'uebersicht_', '.pdf')


PDF_CELL_MAX_CHARS = 600
pdf_lock = threading.Lock()


def generate_pdf(ssd_status=None):
    # Der Cron-Job läuft in einem eigenen Thread ohne Request-Kontext.
    # Lock: Knopf und 18-Uhr-Job sollen nicht gleichzeitig dieselbe Datei schreiben.
    with pdf_lock, app.app_context():
        scheine = (
            Arbeitsschein.query
            .order_by(Arbeitsschein.ae_nummer, Arbeitsschein.vorgang)
            .all()
        )
        filename = f"uebersicht_{datetime.now().strftime('%Y-%m-%d')}.pdf"
        filepath = os.path.join(app.static_folder, filename)
        # Erst in eine Zwischendatei, dann umbenennen: ein Abbruch hinterlässt
        # kein halbes PDF unter dem richtigen Namen.
        tmp_path = filepath + '.tmp'

        # Querformat, damit neun Spalten auf A4 passen. Hochformat mit den
        # alten Spaltenbreiten war breiter als die Seite und die Erzeugung
        # ist mit LayoutError abgebrochen.
        doc = SimpleDocTemplate(
            tmp_path,
            pagesize=landscape(A4),
            leftMargin=0.8 * cm,
            rightMargin=0.8 * cm,
            topMargin=1.0 * cm,
            bottomMargin=1.0 * cm,
            title='Arbeitsschein-Übersicht',
        )
        header_style = ParagraphStyle(
            'pdf-header',
            fontName='Helvetica-Bold',
            fontSize=8,
            leading=10,
            textColor=colors.white,
            alignment=TA_CENTER,
        )
        cell_style = ParagraphStyle(
            'pdf-cell',
            fontName='Helvetica',
            fontSize=8,
            leading=10,
            alignment=TA_LEFT,
        )
        title_style = ParagraphStyle(
            'pdf-title',
            fontName='Helvetica-Bold',
            fontSize=12,
            leading=14,
            textColor=colors.HexColor('#002d5a'),
            alignment=TA_LEFT,
        )

        headers = ["AE-Nummer", "Vorgang", "Mappe", "Firma", "Ort", "Mitarbeiter", "Telefon", "Status", "Bemerkung"]
        data = [[Paragraph(pdf_safe(h), header_style) for h in headers]]
        for s in scheine:
            status_de = {'zurueckgegeben': "Zurück", 'eingezogen': "Eingezogen"}.get(s.status, "In Arbeit")
            row = [
                s.ae_nummer,
                str(s.vorgang),
                str(s.fach),
                s.firma or "-",
                s.ort or "-",
                str(s.personen),
                s.telefonnummer or "-",
                status_de,
                s.bemerkung or "-",
            ]
            # Sehr lange Texte kürzen, eine Zeile höher als die Seite bricht das PDF ab.
            row = [v if len(v) <= PDF_CELL_MAX_CHARS else v[:PDF_CELL_MAX_CHARS] + ' …' for v in row]
            data.append([Paragraph(pdf_safe(value), cell_style) for value in row])

        col_widths = [2.6*cm, 1.8*cm, 1.6*cm, 4.4*cm, 3.4*cm, 2.4*cm, 3.2*cm, 2.6*cm, 5.7*cm]
        table = Table(data, colWidths=col_widths, repeatRows=1)
        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0078DC')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.grey),
            ('LEFTPADDING', (0, 0), (-1, -1), 3),
            ('RIGHTPADDING', (0, 0), (-1, -1), 3),
            ('TOPPADDING', (0, 0), (-1, -1), 3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f3f8fd')]),
        ]))
        title = Paragraph(
            pdf_safe(f"Arbeitsscheine {datetime.now().strftime('%d.%m.%Y %H:%M')} - {len(scheine)} Einträge"),
            title_style,
        )
        try:
            doc.build([title, Spacer(1, 0.4 * cm), table])
            os.replace(tmp_path, filepath)
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        cleanup_old_pdfs(app.static_folder)
        ergebnis = copy_pdf_to_backup_dir(filepath)
        if ssd_status is not None:
            ssd_status.update(ergebnis)
        return filename


def copy_pdf_to_backup_dir(filepath):
    """Legt das PDF zusätzlich auf die externe SSD. Fehler dort brechen den Export nicht ab.

    Gibt {'extern': True/False/None, 'extern_error': Text} zurück; None heißt,
    es ist keine Backup-SSD eingerichtet."""
    if not core.BACKUP_DIR:
        return {'extern': None, 'extern_error': None}
    if not os.path.isdir(core.BACKUP_DIR):
        app.logger.warning('PDF nicht auf SSD kopiert: %s nicht erreichbar', core.BACKUP_DIR)
        return {'extern': False, 'extern_error': 'Backup-SSD nicht erreichbar'}
    try:
        with sicherung_lock:
            alte_tmp_entfernen(core.BACKUP_DIR)
            auf_ssd_kopieren(filepath, os.path.join(core.BACKUP_DIR, os.path.basename(filepath)))
            cleanup_old_pdfs(core.BACKUP_DIR)
    except OSError as e:
        app.logger.exception('PDF konnte nicht auf die SSD kopiert werden')
        return {'extern': False, 'extern_error': str(e)}
    return {'extern': True, 'extern_error': None}

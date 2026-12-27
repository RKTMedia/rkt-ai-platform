"""Native reusable form primitives."""
from PySide6 import QtCore as C, QtWidgets as W
from .theme import SPACING

def label(text='', kind=None, wrap=False):
    widget = W.QLabel(str(text)); widget.setTextFormat(C.Qt.TextFormat.PlainText)
    if kind: widget.setObjectName(kind)
    widget.setWordWrap(wrap); return widget

def text_if_changed(widget, text):
    text = str(text)
    if widget.text() != text: widget.setText(text)

def box(parent=None, margin=18, spacing=12):
    widget = W.QFrame(parent); widget.setProperty('role', 'card'); widget.setObjectName('card')
    layout = W.QVBoxLayout(widget); layout.setContentsMargins(margin, margin, margin, margin); layout.setSpacing(spacing); return widget, layout

def button(text, fn, primary=False, danger=False):
    widget = W.QPushButton(text); widget.setProperty('role', 'primary' if primary else 'secondary'); widget.setProperty('danger', danger)
    widget.clicked.connect(lambda _=False: fn()); return widget

def combo(mapping):
    widget = W.QComboBox()
    for key, value in mapping.items(): widget.addItem(value, key)
    return widget

def select(widget, data):
    index = widget.findData(data)
    if index >= 0 and index != widget.currentIndex(): widget.setCurrentIndex(index)

def row(*widgets):
    layout = W.QHBoxLayout(); layout.setSpacing(SPACING['sm'])
    for widget in widgets:
        if widget is None: layout.addStretch(1)
        else: layout.addWidget(widget)
    return layout


def error_summary(details):
    # Callers sanitize details before handing them to the UI.
    if not details:return 'Операция не выполнена.'
    if 'Traceback' in details or '\n' in details or len(details)>160:
        return 'Операция не выполнена. Доступны технические подробности.'
    return details


def error_dialog(parent,title,details):
    box=W.QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(W.QMessageBox.Icon.Warning)
    box.setTextFormat(C.Qt.TextFormat.PlainText)
    summary=error_summary(details)
    box.setText(summary)
    if summary!=details:box.setDetailedText(details)
    box.exec()

"""Qt item models: stable row identity, incremental updates, no widget-per-cell."""
from PySide6 import QtCore as C, QtWidgets as W
from .reconcile import plan
from .theme import tabular_font

Qt = C.Qt
ID = int(Qt.ItemDataRole.UserRole) + 1

class KeyedRows:
    def replace(self, rows):
        rows = list(rows)
        if self.rows == rows:
            return False
        root = C.QModelIndex()
        for op, i, value in plan(self.rows, rows, self.key):
            if op == 'remove':
                self.beginRemoveRows(root, i, i); self.rows.pop(i); self.endRemoveRows()
            elif op == 'insert':
                self.beginInsertRows(root, i, i); self.rows.insert(i, value); self.endInsertRows()
            elif op == 'move':
                if not self.beginMoveRows(root, i, i, root, value):
                    raise RuntimeError('Invalid model move')
                self.rows.insert(value, self.rows.pop(i)); self.endMoveRows()
            else:
                previous = self.rows[i]; self.rows[i] = value
                self.changed(i, previous, value)
        return True

class RecordTable(C.QAbstractTableModel, KeyedRows):
    def __init__(self, headers, parent=None, *, numeric=()):
        self.numeric = frozenset(numeric)
        super().__init__(parent); self.headers = tuple(headers); self.rows = []
    @staticmethod
    def key(row): return row[0]
    def rowCount(self, parent=C.QModelIndex()): return 0 if parent.isValid() else len(self.rows)
    def columnCount(self, parent=C.QModelIndex()): return 0 if parent.isValid() else len(self.headers)
    def alignment(self, column):
        side = Qt.AlignmentFlag.AlignRight if column in self.numeric else Qt.AlignmentFlag.AlignLeft
        return side | Qt.AlignmentFlag.AlignVCenter
    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.TextAlignmentRole:
            return self.alignment(section)
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole and 0 <= section < len(self.headers): return self.headers[section]
        return None
    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.rows) or not 0 <= index.column() < len(self.headers): return None
        if role == Qt.ItemDataRole.TextAlignmentRole: return self.alignment(index.column())
        if role == Qt.ItemDataRole.FontRole and index.column() in self.numeric:
            parent=self.parent()
            if isinstance(parent,W.QWidget):return tabular_font(parent.font())
        ident, cells = self.rows[index.row()]
        if role in (ID, Qt.ItemDataRole.UserRole): return ident
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole): return str(cells[index.column()])
        return None
    def changed(self, row, old, new):
        for column, (a, b) in enumerate(zip(old[1], new[1])):
            if a != b:
                i = self.index(row, column); self.dataChanged.emit(i, i, [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole])
    def replace(self, records):
        rows = [(ident, tuple(map(str, cells))) for ident, cells in records]
        if any(len(cells) != len(self.headers) for _, cells in rows): raise ValueError('Incorrect column count')
        return KeyedRows.replace(self, rows)

class RecordList(C.QAbstractListModel, KeyedRows):
    """List rows are dictionaries with id, title and optional subtitle."""
    def __init__(self, parent=None): super().__init__(parent); self.rows = []
    @staticmethod
    def key(row): return row['id']
    def rowCount(self, parent=C.QModelIndex()): return 0 if parent.isValid() else len(self.rows)
    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.rows): return None
        row = self.rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole: return row['title']
        if role == Qt.ItemDataRole.UserRole: return row
        if role == ID: return row['id']
        if role == Qt.ItemDataRole.ToolTipRole: return row['title'] + ('\n' + row['subtitle'] if row.get('subtitle') else '')
        return None
    def changed(self, row, old, new):
        i = self.index(row, 0); self.dataChanged.emit(i, i, [])


def table(headers, *, numeric=()):
    view = W.QTableView(); model = RecordTable(headers, view, numeric=numeric); view.setModel(model)
    view.verticalHeader().hide(); view.setShowGrid(False); view.setAlternatingRowColors(True)
    view.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
    view.setSelectionMode(W.QAbstractItemView.SelectionMode.SingleSelection)
    view.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
    view.horizontalHeader().setSectionResizeMode(W.QHeaderView.ResizeMode.Interactive)
    view.horizontalHeader().setStretchLastSection(True); view.horizontalHeader().setDefaultSectionSize(145)
    view.verticalHeader().setDefaultSectionSize(36); view.setWordWrap(False)
    view.setTextElideMode(Qt.TextElideMode.ElideRight)
    return view


def selected(view):
    index = view.currentIndex()
    return index.data(ID) if index.isValid() else None


def fill(view, records):
    """Preserve selection and viewport even on insert/remove/reorder."""
    model = view.model(); old = selected(view); scroll = view.verticalScrollBar().value()
    blocker = C.QSignalBlocker(view.selectionModel())
    try:
        changed = model.replace(records)
        if changed:
            if old is not None:
                row = next((i for i, record in enumerate(model.rows) if record[0] == old), None)
                if row is not None:
                    if selected(view)!=old:view.selectRow(row)
                else:
                    view.selectionModel().clear(); view.setCurrentIndex(C.QModelIndex())
            else:
                view.selectionModel().clear(); view.setCurrentIndex(C.QModelIndex())
            view.verticalScrollBar().setValue(scroll)
        return changed
    finally: del blocker

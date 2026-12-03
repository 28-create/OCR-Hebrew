"""Aleph OCR v0.5 settings dialog (offline OCR + optional opt-in AI Vision)."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontDatabase, QKeySequence
from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QFormLayout,
    QCheckBox,
    QComboBox,
    QSpinBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QDialogButtonBox,
    QKeySequenceEdit,
    QTabWidget,
    QWidget,
    QScrollArea,
)

from ocr.vision_api import (
    AiConfig,
    DEFAULT_CUSTOM_URL,
    DEFAULT_MODELS,
    protect_secret,
)


class SettingsDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.t = window.t
        self.values = {}
        self.setWindowTitle(self.t('settings'))
        self.setLayoutDirection(window.layoutDirection())
        self.resize(690, 560)
        outer = QVBoxLayout(self)
        tabs = QTabWidget()
        self.tabs = tabs
        outer.addWidget(tabs)

        def section(key):
            body = QWidget()
            form = QFormLayout(body)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            form.setVerticalSpacing(14)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(body)
            tabs.addTab(scroll, self.t(key))
            return form

        def label(key, help_key=None):
            widget = QWidget()
            row = QHBoxLayout(widget)
            row.setContentsMargins(0, 0, 0, 0)
            row.addWidget(QLabel(self.t(key)))
            if help_key:
                info = QLabel('ⓘ')
                info.setToolTip(self.t(help_key))
                info.setAccessibleName(self.t(help_key))
                row.addWidget(info)
            row.addStretch()
            return widget

        def combo(form, setting, title, choices, default, help_key=None):
            control = QComboBox()
            for text, value in choices:
                control.addItem(text, value)
            current = window.settings.value(setting, default)
            control.setCurrentIndex(max(0, control.findData(current)))
            if help_key:
                control.setToolTip(self.t(help_key))
            form.addRow(label(title, help_key), control)
            self.values[setting] = control
            return control

        def check(form, setting, title, default=False, help_key=None):
            control = QCheckBox()
            control.setChecked(window.settings.value(setting, default, type=bool))

            def update_text():
                control.setText(('✓ ' if control.isChecked() else '') + self.t(title))

            control.toggled.connect(update_text)
            update_text()
            if help_key:
                control.setToolTip(self.t(help_key))
            form.addRow(control)
            self.values[setting] = control
            return control

        # Tab 0: General
        general = section('general_settings')
        combo(
            general,
            'language',
            'interface_language',
            [('עברית', 'he'), ('Français', 'fr'), ('English', 'en')],
            'he',
        )
        check(general, 'v04_always_on_top', 'pin', False, 'top_help')
        check(general, 'start_maximized', 'start_maximized')
        check(general, 'v06_check_updates', 'check_updates', True, 'check_updates_help')
        check_now_btn = QPushButton(self.t('check_updates_now'))
        check_now_btn.clicked.connect(lambda: window.check_for_updates(manual=True))
        general.addRow(check_now_btn)

        # Tab 1: OCR
        ocr = section('ocr_settings')
        combo(
            ocr,
            'v04_script',
            'writing',
            [(self.t('auto'), 'auto'), (self.t('square'), 'square'), (self.t('rashi'), 'rashi')],
            'auto',
            'writing_help',
        )
        combo(
            ocr,
            'v04_profile',
            'profile',
            [(self.t('torah'), 'torah'), (self.t('general'), 'general')],
            'torah',
            'profile_help',
        )
        check(ocr, 'v04_eng', 'latin_eng', False, 'latin_help')
        check(ocr, 'v04_fra', 'latin_fra', False, 'latin_help')
        check(ocr, 'v04_join_lines', 'join_lines', True, 'join_lines_help')
        check(ocr, 'v05_deskew', 'deskew', False, 'deskew_help')
        check(ocr, 'v05_enhance_scan', 'enhance_scan', True, 'enhance_scan_help')
        combo(
            ocr,
            'v04_nikud',
            'nikud',
            [
                (self.t('nikud_keep'), 'keep'),
                (self.t('nikud_hide'), 'hide'),
                (self.t('nikud_remove'), 'remove'),
            ],
            'keep',
            'nikud_help',
        )
        note = QLabel(self.t('raw_help'))
        note.setWordWrap(True)
        ocr.addRow(note)

        # Tab 2: Capture
        capture = section('capture_settings')
        shortcut = QKeySequenceEdit(QKeySequence(window.settings.value('v04_shortcut', 'Ctrl+Shift+O')))
        shortcut.setMaximumSequenceLength(1)
        shortcut.setToolTip(self.t('shortcut_help'))
        self.values['v04_shortcut'] = shortcut
        capture.addRow(label('shortcuts', 'shortcut_help'), shortcut)
        check(capture, 'retain_image', 'retain_image', True, 'retain_help')
        check(capture, 'v05_auto_copy', 'auto_copy', False, 'auto_copy_help')
        combo(
            capture,
            'v04_after_capture',
            'after_capture',
            [(self.t('preview_first'), 'preview'), (self.t('recognize_after'), 'recognize')],
            'recognize',
            'after_help',
        )

        # Tab 3: Display
        display = section('display_settings')
        fonts = sorted(set(QFontDatabase.families(QFontDatabase.WritingSystem.Hebrew)) | {'Arial'})
        font = combo(display, 'font', 'font', [(f, f) for f in fonts], 'Arial', 'font_help')
        size = QSpinBox()
        size.setRange(8, 72)
        size.setValue(window.settings.value('font_size', 18, type=int))
        self.values['font_size'] = size
        display.addRow(self.t('size'), size)
        preview = QLabel('שָׁלוֹם — רש״י — Exemple 123')
        preview.setWordWrap(True)

        def update_preview():
            preview.setFont(QFont(font.currentText(), size.value()))

        font.currentTextChanged.connect(update_preview)
        size.valueChanged.connect(update_preview)
        update_preview()
        display.addRow(preview)

        # Tab 4: Optional AI Vision (opt-in)
        ai_tab = section('ai_settings')
        ai_config = AiConfig.from_settings(window.settings)
        privacy = QLabel(self.t('ai_privacy_note'))
        privacy.setObjectName('privacyBadge')
        privacy.setWordWrap(True)
        ai_tab.addRow(privacy)

        self.ai_provider = QComboBox()
        self.ai_provider.addItem('Google Gemini', 'gemini')
        self.ai_provider.addItem('OpenAI', 'openai')
        self.ai_provider.addItem('Compatible OpenAI / Ollama local', 'custom')
        self.ai_provider.setCurrentIndex(max(0, self.ai_provider.findData(ai_config.provider)))
        ai_tab.addRow(label('ai_provider'), self.ai_provider)
        self.values['v05_ai_provider'] = self.ai_provider

        self.ai_model = QLineEdit(ai_config.model)
        ai_tab.addRow(label('ai_model'), self.ai_model)
        self.values['v05_ai_model'] = self.ai_model

        self.ai_url = QLineEdit(ai_config.base_url)
        self.ai_url.setPlaceholderText(DEFAULT_CUSTOM_URL)
        ai_tab.addRow(label('ai_url'), self.ai_url)
        self.values['v05_ai_url'] = self.ai_url

        key_row = QWidget()
        key_layout = QHBoxLayout(key_row)
        key_layout.setContentsMargins(0, 0, 0, 0)
        self.ai_key = QLineEdit(ai_config.api_key)
        self.ai_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.ai_key.setPlaceholderText('sk-… / AIza…')
        key_layout.addWidget(self.ai_key, 1)
        clear_key_btn = QPushButton(self.t('ai_clear_key'))
        clear_key_btn.clicked.connect(self.ai_key.clear)
        key_layout.addWidget(clear_key_btn)
        ai_tab.addRow(label('ai_key'), key_row)

        def sync_provider():
            prov = self.ai_provider.currentData()
            self.ai_url.setEnabled(prov == 'custom')
            current_model = self.ai_model.text().strip()
            if not current_model or current_model in DEFAULT_MODELS.values():
                self.ai_model.setText(DEFAULT_MODELS[prov])

        self.ai_provider.currentIndexChanged.connect(sync_provider)
        sync_provider()

        # Tab 5: Advanced
        advanced = section('advanced_settings')
        combo(
            advanced,
            'v04_resolution',
            'resolution',
            [(self.t('automatic'), 'auto'), ('300 DPI', '300'), ('360 DPI', '360'), ('450 DPI', '450')],
            'auto',
            'resolution_help',
        )
        check(advanced, 'v04_diagnostics', 'diagnostics')

        self.error = QLabel()
        self.error.setWordWrap(True)
        outer.addWidget(self.error)
        buttons = QDialogButtonBox()
        buttons.addButton(self.t('save'), QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(self.t('cancel'), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

    def save(self):
        sequence = self.values['v04_shortcut'].keySequence()
        if sequence.isEmpty() or not (
            sequence[0].keyboardModifiers()
            & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)
        ):
            self.error.setText(self.t('shortcut_help') + ' (Ctrl / Alt)')
            return
        for key, widget in self.values.items():
            if isinstance(widget, QComboBox):
                value = widget.currentData()
            elif isinstance(widget, QCheckBox):
                value = widget.isChecked()
            elif isinstance(widget, QSpinBox):
                value = widget.value()
            elif isinstance(widget, QLineEdit):
                value = widget.text().strip()
            else:
                value = widget.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
            self.window.settings.setValue(key, value)
        self.window.settings.setValue('v05_ai_key', protect_secret(self.ai_key.text().strip()))
        self.accept()


def show_settings(window, tab=None):
    dialog = SettingsDialog(window)
    if tab is not None:
        dialog.tabs.setCurrentIndex(tab)
    if dialog.exec() == QDialog.DialogCode.Accepted:
        window.apply_preferences()

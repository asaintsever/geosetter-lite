"""
Main Window - Image list and viewer
"""
from pathlib import Path
from typing import List, Optional
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QSplitter,
    QTableWidget, QTableWidgetItem, QLabel, QScrollArea, QMenu,
    QHeaderView, QMessageBox, QDialog, QPushButton, QApplication
)
from PySide6.QtCore import Qt, Signal, QEvent, QSize, QPoint, QRect, QTimer, QThreadPool, QRunnable, QObject
from PySide6.QtGui import QPixmap, QAction, QImage, QKeyEvent, QIcon, QPainter, QColor, QPen
from PIL import Image, ImageOps
from ..models.image_model import ImageModel
from ..services.file_scanner import FileScanner
from ..services.exiftool_service import ExifToolService, ExifToolError
from ..services.c2pa_service import C2paService, C2paReport
from .content_credentials import (
    ContentCredentialsPopup,
    C2paBadgeWidget,
    BADGE_MARGIN_CSS,
)
from .metadata_editor import MetadataEditor
from .map_panel import MapPanel
from .table_delegates import CountryDelegate, DateTimeDelegate, TZOffsetDelegate
from ..core.utils import format_date, format_file_size, format_gps_coordinates
from ..services.reverse_geocoding_service import ReverseGeocodingService
from .geocoding_dialog import GeocodingDialog
from ..core.config import Config
from .settings_dialog import SettingsDialog
from ..services.ai_service import AIService
from .similarity_dialog import SimilarityDialog
from .geolocation_dialog import GeolocationDialog
from .progress_dialog import ProgressDialog
from .quick_edit_dialog import QuickEditDialog
from .rename_dialog import RenameDialog
from .date_time_shift_dialog import DateTimeShiftDialog
from .error_dialog import show_exiftool_error
from .directory_toolbar import DirectoryToolbar
from .rotate_dialog import RotateDialog
from .. import __version__


class _C2paVerifyEmitter(QObject):
    """Signal bridge delivering C2PA verification results to the UI thread."""

    finished = Signal(Path, object)


class _C2paVerifyTask(QRunnable):
    """Runs C2PA verification off the UI thread."""

    def __init__(self, service: C2paService, filepath: Path,
                 emitter: _C2paVerifyEmitter):
        super().__init__()
        self._service = service
        self._filepath = filepath
        self._emitter = emitter

    def run(self):
        try:
            report = self._service.verify(self._filepath)
        except Exception as exc:  # defensive: never crash the worker
            report = C2paReport(error=str(exc))
        self._emitter.finished.emit(self._filepath, report)


class MainWindow(QMainWindow):
    """Main application window"""
    
    def __init__(self, directory: Path, exiftool_service: ExifToolService):
        """
        Initialize the main window
        
        Args:
            directory: Directory containing images to display
            exiftool_service: ExifTool service instance
        """
        super().__init__()
        self.directory = directory
        self.exiftool_service = exiftool_service
        self.images: List[ImageModel] = []
        self.current_image: Optional[ImageModel] = None
        self.current_pixmap: Optional[QPixmap] = None  # Store original pixmap for resizing

        # C2PA / Content Credentials state
        self.c2pa_service = C2paService()
        self.c2pa_badge: Optional[C2paBadgeWidget] = None
        self._c2pa_pending: set = set()
        self._c2pa_emitters: List[QObject] = []
        self._c2pa_popup: Optional[ContentCredentialsPopup] = None
        self._c2pa_popup_anchor: Optional[QPoint] = None
        self.reverse_geocoding_service = ReverseGeocodingService()
        
        # Timer for debouncing resize events
        self.resize_timer = QTimer()
        self.resize_timer.setSingleShot(True)
        self.resize_timer.timeout.connect(self._scale_and_display_image)
        
        # Initialize AI service
        ai_settings = Config.get_ai_settings()
        self.ai_service = AIService(ai_settings['model_cache_dir'])
        
        self.setWindowTitle(f"Image Metadata Viewer - {directory.name}")
        self.setMinimumSize(600, 400)
        
        # Set initial window size to 80% of screen and center it
        screen = QApplication.primaryScreen()
        screen_geometry = screen.availableGeometry()
        initial_width = int(screen_geometry.width() * 0.80)
        initial_height = int(screen_geometry.height() * 0.80)
        self.resize(initial_width, initial_height)
        
        # Center the window
        window_geometry = self.frameGeometry()
        center_point = screen_geometry.center()
        window_geometry.moveCenter(center_point)
        self.move(window_geometry.topLeft())
        
        # Column metadata mapping for clear operations
        self.column_metadata_map = {
            0: None,  # Filename - cannot be cleared
            1: {'tags': ['EXIF:DateTimeOriginal', 'XMP-exif:DateTimeOriginal'], 'field': 'taken_date'},
            2: {'tags': ['EXIF:TimeZoneOffset', 'EXIF:OffsetTime', 'EXIF:OffsetTimeOriginal', 'EXIF:OffsetTimeDigitized'], 'field': 'tz_offset'},
            3: {'tags': ['EXIF:GPSLatitude', 'EXIF:GPSLongitude', 'EXIF:GPSLatitudeRef', 'EXIF:GPSLongitudeRef'], 'field': 'gps_coordinates'},
            4: {'tags': ['XMP-photoshop:City', 'IPTC:City'], 'field': 'city'},
            5: {'tags': ['XMP-iptcCore:Location', 'IPTC:Sub-location'], 'field': 'sublocation'},
            6: {'tags': ['IPTC:Headline', 'XMP-photoshop:Headline'], 'field': 'headline'},
            7: {'tags': ['EXIF:Model'], 'field': 'camera_model'},
            8: None,  # Size - cannot be cleared
            9: {'tags': ['EXIF:GPSDateStamp', 'EXIF:GPSTimeStamp', 'XMP-exif:GPSDateTime'], 'field': 'gps_date'},
            10: {'tags': ['XMP-photoshop:Country', 'IPTC:Country-PrimaryLocationName', 'XMP-iptcCore:CountryCode', 'IPTC:Country-PrimaryLocationCode'], 'field': 'country'},
            11: {'tags': ['IPTC:Keywords', 'XMP-dc:Subject'], 'field': 'keywords'},
            12: {'tags': ['EXIF:CreateDate', 'XMP-exif:DateTimeDigitized'], 'field': 'created_date'}
        }
        
        self.init_ui()
        self.load_images()
    
    def init_ui(self):
        """Initialize the user interface"""
        # Central widget
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        
        # Main layout
        main_layout = QVBoxLayout()
        central_widget.setLayout(main_layout)
        
        # Create main horizontal splitter (left side | right side)
        main_splitter = QSplitter(Qt.Orientation.Horizontal)
        
        # LEFT SIDE: Vertical splitter for image list (top) and image viewer (bottom)
        left_splitter = QSplitter(Qt.Orientation.Vertical)
        
        # Create a container widget for the directory toolbar and table
        table_container = QWidget()
        table_layout = QVBoxLayout()
        table_layout.setContentsMargins(0, 0, 0, 0)
        table_layout.setSpacing(5)
        table_container.setLayout(table_layout)
        
        # Add directory toolbar
        self.directory_toolbar = DirectoryToolbar(self.directory)
        self.directory_toolbar.directory_changed.connect(self.on_directory_changed)
        table_layout.addWidget(self.directory_toolbar)
        
        # Top-left panel - Image list table
        self.table = QTableWidget()
        self.table.setColumnCount(13)
        self.table.setHorizontalHeaderLabels([
            "Filename",           # 0
            "Taken Date",        # 1
            "TZ Offset",         # 2
            "GPS Coordinates",   # 3
            "City",              # 4
            "Sublocation",       # 5
            "Headline",          # 6
            "Camera Model",      # 7
            "Size",              # 8
            "GPS Date",          # 9
            "Country",           # 10
            "Keywords",          # 11
            "Created Date"       # 12
        ])
        
        # Configure table
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        
        # Make scrollbars always visible
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        
        # Force scrollbars to be visible on macOS (override system auto-hide behavior)
        # Get the scrollbars and make them always visible
        h_scrollbar = self.table.horizontalScrollBar()
        v_scrollbar = self.table.verticalScrollBar()
        if h_scrollbar:
            h_scrollbar.setStyleSheet("QScrollBar:horizontal { height: 15px; }")
        if v_scrollbar:
            v_scrollbar.setStyleSheet("QScrollBar:vertical { width: 15px; }")
        
        # Connect signals
        self.table.itemSelectionChanged.connect(self.on_selection_changed)
        self.table.customContextMenuRequested.connect(self.show_context_menu)
        self.table.itemDoubleClicked.connect(self.on_table_double_click)
        self.table.itemChanged.connect(self.on_item_changed)
        
        # Install event filter to handle Delete/Backspace keys
        self.table.installEventFilter(self)
        
        # Adjust column widths
        header = self.table.horizontalHeader()
        # All columns use Interactive mode (user can resize)
        for i in range(0, 13):
            header.setSectionResizeMode(i, QHeaderView.ResizeMode.Interactive)
        
        # Set reasonable default widths for columns
        self.table.setColumnWidth(0, 200)  # Filename
        self.table.setColumnWidth(1, 150)  # Taken Date
        self.table.setColumnWidth(2, 100)  # TZ Offset
        self.table.setColumnWidth(3, 150)  # GPS Coordinates
        self.table.setColumnWidth(4, 120)  # City
        self.table.setColumnWidth(5, 120)  # Sublocation
        self.table.setColumnWidth(6, 150)  # Headline
        self.table.setColumnWidth(7, 120)  # Camera Model
        self.table.setColumnWidth(8, 80)   # Size
        self.table.setColumnWidth(9, 150)  # GPS Date
        self.table.setColumnWidth(10, 150) # Country
        self.table.setColumnWidth(11, 200) # Keywords
        self.table.setColumnWidth(12, 150) # Created Date
        
        # Set custom delegates for country column
        country_col = 10   # Country column index
        self.table.setItemDelegateForColumn(country_col, CountryDelegate(self, self.table))
        
        # Set DateTimeDelegate for date columns
        datetime_delegate = DateTimeDelegate(self, self.table)
        self.table.setItemDelegateForColumn(1, datetime_delegate)   # Taken Date
        self.table.setItemDelegateForColumn(9, datetime_delegate)   # GPS Date
        self.table.setItemDelegateForColumn(12, datetime_delegate)  # Created Date
        
        # Set TZOffsetDelegate for TZ Offset column
        tz_offset_col = 2  # TZ Offset column index
        self.table.setItemDelegateForColumn(tz_offset_col, TZOffsetDelegate(self, self.table))
        
        # Setup header with clear buttons
        self._setup_header_buttons()
        
        # Add table to container layout
        table_layout.addWidget(self.table)
        
        # Add table container to left splitter
        left_splitter.addWidget(table_container)
        
        # Bottom-left panel - Image viewer
        self.image_viewer = QLabel()
        self.image_viewer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_viewer.setStyleSheet("background-color: #2b2b2b; color: #888;")
        self.image_viewer.setText("Select an image to view")
        self.image_viewer.setScaledContents(False)  # We'll handle scaling manually
        self.image_viewer.installEventFilter(self)  # Re-position the C2PA badge on label resize

        # Content Credentials badge overlaid on the image viewer (hidden until
        # an image carrying C2PA data is displayed)
        self.c2pa_badge = C2paBadgeWidget(self.image_viewer)
        self.c2pa_badge.hide()
        self.c2pa_badge.clicked.connect(self._on_c2pa_badge_clicked)
        
        # Scroll area for image viewer
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidget(self.image_viewer)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setMinimumHeight(200)
        self.scroll_area.installEventFilter(self)  # Install event filter to catch resize events
        
        left_splitter.addWidget(self.scroll_area)
        
        # Set initial left splitter sizes (60% table, 40% viewer)
        left_splitter.setSizes([400, 300])
        
        # Add left side to main splitter
        main_splitter.addWidget(left_splitter)
        
        # RIGHT SIDE: Map panel (with toolbar)
        self.map_panel = MapPanel()
        self.map_panel.setMinimumWidth(300)
        
        # Connect map panel signals
        self.map_panel.update_coordinates_requested.connect(self.update_selected_images_gps)
        self.map_panel.set_marker_from_selection_requested.connect(self.set_marker_from_selected_image)
        self.map_panel.repair_metadata_requested.connect(self.repair_selected_images_metadata)
        self.map_panel.set_taken_date_from_creation_requested.connect(self.set_taken_date_from_creation)
        self.map_panel.set_gps_date_from_taken_requested.connect(self.set_gps_date_from_taken)
        self.map_panel.map_widget.map_clicked.connect(self.on_map_clicked)
        
        main_splitter.addWidget(self.map_panel)
        
        # Set initial main splitter sizes (60% left, 40% right)
        main_splitter.setSizes([700, 500])
        
        main_layout.addWidget(main_splitter)
        
        # Create menu bar
        self._create_menu_bar()
        
        # Status bar
        self.statusBar().showMessage("Ready")
    
    def _create_menu_bar(self):
        """Create the application menu bar"""
        menubar = self.menuBar()
        
        # File menu
        file_menu = menubar.addMenu("File")
        
        # Rename Photos
        rename_action = QAction("Rename Photos...", self)
        rename_action.triggered.connect(self._rename_photos)
        file_menu.addAction(rename_action)

        # Rotate Photos
        rotate_action = QAction("Rotate Photos...", self)
        rotate_action.triggered.connect(self._rotate_photos)
        file_menu.addAction(rotate_action)
        
        
        # AI Tools menu
        ai_menu = menubar.addMenu("AI Tools")
        
        # Photo Similarity
        similarity_action = QAction("Find Similar Photos...", self)
        similarity_action.triggered.connect(self._find_similar_photos)
        ai_menu.addAction(similarity_action)
        
        # Geolocation
        geolocation_action = QAction("Predict Locations...", self)
        geolocation_action.triggered.connect(self._predict_locations)
        ai_menu.addAction(geolocation_action)
        
        ai_menu.addSeparator()
        
        # Settings
        settings_action = QAction("Settings...", self)
        settings_action.triggered.connect(self._show_ai_settings)
        ai_menu.addAction(settings_action)
        
        # Application menu (Help menu on most platforms)
        help_menu = menubar.addMenu("Help")
        
        # About action
        about_action = QAction("About GeoSetter Lite", self)
        about_action.triggered.connect(self._show_about_dialog)
        help_menu.addAction(about_action)
    
    def _show_about_dialog(self):
        """Show the About dialog"""
        about_text = f"""
        <h2>GeoSetter Lite</h2>
        <p><b>Version:</b> {__version__}</p>
        <p><b>Description:</b> Image Metadata Viewer and Editor</p>
        <br>
        <p>A comprehensive application for viewing and editing EXIF/IPTC/XMP metadata 
        of images with advanced geotagging capabilities and reverse geocoding.</p>
        <br>
        <p><b>Features:</b></p>
        <ul>
            <li>Interactive map with GPS coordinate management</li>
            <li>Reverse geocoding using OpenStreetMap Nominatim</li>
            <li>Comprehensive metadata editing</li>
            <li>AI-powered geolocation prediction and similarity detection</li>
            <li>Batch operations support</li>
            <li>Timezone and date/time management</li>
            <li>Keywords auto-update with country information</li>
        </ul>
        <br>
        <p><b>Built with:</b> PySide6, ExifTool, OpenStreetMap, Leaflet</p>
        <p><b>License:</b> Apache 2.0</p>
        """
        
        QMessageBox.about(self, "About GeoSetter Lite", about_text)
    
    def _rename_photos(self):
        """Show the rename photos dialog"""
        if not self.images:
            QMessageBox.information(
                self,
                "No Images",
                "No images loaded. Please open a directory with images first."
            )
            return
        
        # Create and show rename dialog
        dialog = RenameDialog(self.images, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            # Refresh the table to show updated filenames
            self.load_images()
            self.statusBar().showMessage(
                f"Successfully renamed files",
                3000
            )

    def _rotate_photos(self):
        """Show the rotate photos dialog"""
        if not self.images:
            QMessageBox.information(
                self,
                "No Images",
                "No images loaded. Please open a directory with images first."
            )
            return

        dialog = RotateDialog(self.images, self.exiftool_service, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.reload_images([img.filepath for img in self.images])
            self.statusBar().showMessage(
                f"Successfully rotated images",
                3000
            )

    def _date_time_shift(self):
        """Show the date/time shift dialog"""
        selected_rows = self.table.selectionModel().selectedRows()
        if not selected_rows:
            QMessageBox.information(
                self,
                "No Images Selected",
                "Please select one or more images to shift the date/time."
            )
            return

        dialog = DateTimeShiftDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            time_shift, operation = dialog.get_time_shift()
            
            if not any(time_shift.values()):
                self.statusBar().showMessage("No time shift specified.", 3000)
                return

            selected_images = []
            for row in selected_rows:
                item = self.table.item(row.row(), 0)
                if item:
                    image = item.data(Qt.ItemDataRole.UserRole)
                    if image:
                        selected_images.append(image)
            
            filepaths = [img.filepath for img in selected_images]

            try:
                self.exiftool_service.shift_date_time(filepaths, time_shift, operation)
                self.statusBar().showMessage(f"Successfully shifted date/time for {len(filepaths)} images.", 5000)
                self.reload_images(filepaths)
            except Exception as e:
                show_exiftool_error(
                    "Error Shifting Date/Time",
                    "Failed to shift date/time:",
                    str(e),
                    self
                )
    
    def load_images(self):
        """Load images from the directory"""
        self.statusBar().showMessage("Loading images...")
        
        # Create file scanner
        scanner = FileScanner(self.exiftool_service)
        
        # Scan directory
        self.images = scanner.scan_directory(self.directory)
        
        # Populate table
        self.populate_table()
        
        # Update map with all images that have GPS coordinates
        self.update_all_images_on_map()
        
        self.statusBar().showMessage(f"Loaded {len(self.images)} images")
    
    def on_directory_changed(self, new_directory: Path):
        """
        Handle directory change from the toolbar
        
        Args:
            new_directory: The newly selected directory
        """
        self.directory = new_directory
        self.setWindowTitle(f"Image Metadata Viewer - {new_directory.name}")
        
        # Clear current selection and image viewer
        self.table.clearSelection()
        self.current_image = None
        self.current_pixmap = None
        if self.c2pa_badge is not None:
            self.c2pa_badge.hide()
        self._close_c2pa_popup()
        self.image_viewer.clear()
        self.image_viewer.setText("Select an image to view")
        
        # Load images from the new directory
        self.load_images()

    
    def populate_table(self):
        """Populate the table with image data"""
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(self.images))
        
        # Block signals during table population to avoid triggering on_item_changed
        self.table.blockSignals(True)
        
        for row, image in enumerate(self.images):
            # Filename (0) - read-only, can only be changed via Rename dialog
            filename_item = QTableWidgetItem(image.filename)
            filename_item.setData(Qt.ItemDataRole.UserRole, image)
            filename_item.setFlags(filename_item.flags() & ~Qt.ItemFlag.ItemIsEditable)  # Read-only
            self.table.setItem(row, 0, filename_item)
            
            # Taken Date (1) - editable with date picker
            taken_date_str = format_date(image.taken_date) if image.taken_date else ""
            taken_date_item = QTableWidgetItem(taken_date_str)
            taken_date_item.setFlags(taken_date_item.flags() | Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 1, taken_date_item)
            
            # TZ Offset (2) - editable with dropdown
            tz_offset_item = QTableWidgetItem(image.tz_offset or "")
            tz_offset_item.setFlags(tz_offset_item.flags() | Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 2, tz_offset_item)
            
            # GPS Coordinates (3) - editable
            gps_item = QTableWidgetItem(
                format_gps_coordinates(image.gps_latitude, image.gps_longitude)
            )
            gps_item.setFlags(gps_item.flags() | Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 3, gps_item)
            
            # City (4) - editable
            city_item = QTableWidgetItem(image.city or "")
            city_item.setFlags(city_item.flags() | Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 4, city_item)
            
            # Sublocation (5) - editable
            sublocation_item = QTableWidgetItem(image.sublocation or "")
            sublocation_item.setFlags(sublocation_item.flags() | Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 5, sublocation_item)
            
            # Headline (6) - editable
            headline_item = QTableWidgetItem(image.headline or "")
            headline_item.setFlags(headline_item.flags() | Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 6, headline_item)
            
            # Camera Model (7) - editable
            camera_item = QTableWidgetItem(image.camera_model or "")
            camera_item.setFlags(camera_item.flags() | Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 7, camera_item)
            
            # Size (8) - read-only
            size_item = QTableWidgetItem(format_file_size(image.size))
            size_item.setFlags(size_item.flags() & ~Qt.ItemFlag.ItemIsEditable)  # Read-only
            self.table.setItem(row, 8, size_item)
            
            # GPS Date (9) - editable with date picker
            gps_date_str = format_date(image.gps_date) if image.gps_date else ""
            gps_date_item = QTableWidgetItem(gps_date_str)
            gps_date_item.setFlags(gps_date_item.flags() | Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 9, gps_date_item)
            
            # Country (10) - editable with dropdown
            country_item = QTableWidgetItem(image.country or "")
            country_item.setFlags(country_item.flags() | Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 10, country_item)
            
            # Keywords (11) - editable, semicolon-separated for display
            keywords_str = "; ".join(image.keywords) if image.keywords else ""
            keywords_item = QTableWidgetItem(keywords_str)
            keywords_item.setFlags(keywords_item.flags() | Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 11, keywords_item)
            
            # Created Date (12) - editable with date picker
            created_date_str = format_date(image.created_date) if image.created_date else ""
            created_date_item = QTableWidgetItem(created_date_str)
            created_date_item.setFlags(created_date_item.flags() | Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 12, created_date_item)
        
        # Unblock signals after population is complete
        self.table.blockSignals(False)
        
        self.table.setSortingEnabled(True)
    
    def on_selection_changed(self):
        """Handle selection change in the table"""
        selected_rows = self.table.selectionModel().selectedRows()
        
        if selected_rows:
            # Get the first selected row for image display
            row = selected_rows[0].row()
            item = self.table.item(row, 0)
            
            if item:
                image = item.data(Qt.ItemDataRole.UserRole)
                if image:
                    self.display_image(image)
            
            # Update map to highlight selected images
            self.update_all_images_on_map()
            
            # Enable/disable set marker action based on whether selected image has GPS
            has_gps = False
            if len(selected_rows) == 1:
                item = self.table.item(selected_rows[0].row(), 0)
                if item:
                    image = item.data(Qt.ItemDataRole.UserRole)
                    if image and image.gps_latitude is not None and image.gps_longitude is not None:
                        has_gps = True
            
            self.map_panel.enable_set_marker_action(has_gps)
            
            # Enable repair action if any images are selected
            self.map_panel.enable_repair_action(len(selected_rows) > 0)
            
            # Check if any selected image needs Taken Date or GPS Date
            needs_taken_date = False
            needs_gps_date = False
            for row in selected_rows:
                item = self.table.item(row.row(), 0)
                if item:
                    image = item.data(Qt.ItemDataRole.UserRole)
                    if image:
                        if not image.taken_date:
                            needs_taken_date = True
                        if image.taken_date and not image.gps_date:
                            needs_gps_date = True
            
            self.map_panel.enable_set_taken_date_action(needs_taken_date)
            self.map_panel.enable_set_gps_date_action(needs_gps_date)
            
            # Enable update GPS button if active marker exists and images are selected
            active_marker = self.map_panel.map_widget.get_active_marker()
            self.map_panel.enable_update_coords_action(active_marker is not None)
        else:
            # Still show all images on map, just none selected
            self.update_all_images_on_map()
            self.map_panel.enable_set_marker_action(False)
            self.map_panel.enable_repair_action(False)
            self.map_panel.enable_set_taken_date_action(False)
            self.map_panel.enable_set_gps_date_action(False)
            # Disable update GPS button when no selection
            self.map_panel.enable_update_coords_action(False)
    
    def update_keywords_with_country(self, row: int, country_name: str, country_code: str):
        """
        Update keywords to include country name and country code (for table delegate calls).
        This is called after the country delegate has already written the country metadata.
        
        Args:
            row: Row index in the table
            country_name: Country name to add
            country_code: Country code to add
        """
        # Get the image
        filename_item = self.table.item(row, 0)
        if not filename_item:
            return
        
        image = filename_item.data(Qt.ItemDataRole.UserRole)
        if not image:
            return
        
        try:
            # Use centralized update_image_field to get keywords metadata
            metadata = self.update_image_field(image, 'country_code', country_code)
            
            # Write only keywords metadata (country was already written by delegate)
            if 'IPTC:Keywords' in metadata:
                keywords_metadata = {
                    'IPTC:Keywords': metadata['IPTC:Keywords'],
                    'XMP-dc:Subject': metadata['XMP-dc:Subject']
                }
                self.exiftool_service.write_metadata([image.filepath], keywords_metadata)
            
            # Update the keywords column display
            keywords_item = self.table.item(row, 11)
            if keywords_item:
                new_keywords_str = "; ".join(image.keywords) if image.keywords else ""
                keywords_item.setText(new_keywords_str)
        except Exception as e:
            self.statusBar().showMessage(f"Error updating keywords: {e}")
    
    def on_item_changed(self, item: QTableWidgetItem):
        """Handle changes to editable table items"""
        # Temporarily block signals to prevent recursion
        self.table.blockSignals(True)
        
        try:
            row = item.row()
            col = item.column()
            new_value = item.text().strip()
            
            # Get the image for this row
            filename_item = self.table.item(row, 0)
            if not filename_item:
                return
            
            image = filename_item.data(Qt.ItemDataRole.UserRole)
            if not image:
                return
            
            # Handle filename column (column 0)
            if col == 0:
                # Filename cannot be empty
                if not new_value:
                    # Revert to original filename
                    item.setText(image.filename)
                    self.statusBar().showMessage("Filename cannot be empty")
                    return
                
                # If filename changed, rename the file
                if new_value != image.filename:
                    try:
                        old_path = image.filepath
                        new_path = old_path.parent / new_value
                        
                        # Check if new filename already exists
                        if new_path.exists():
                            QMessageBox.warning(
                                self,
                                "File Exists",
                                f"A file named '{new_value}' already exists in this directory."
                            )
                            # Revert to original filename
                            item.setText(image.filename)
                            return
                        
                        # Rename the file
                        old_path.rename(new_path)
                        
                        # Check if ExifTool backup exists and rename it too
                        old_backup_path = old_path.parent / (old_path.name + "_original")
                        if old_backup_path.exists():
                            new_backup_path = new_path.parent / (new_path.name + "_original")
                            try:
                                old_backup_path.rename(new_backup_path)
                            except Exception as backup_error:
                                # Log warning but don't fail the rename operation
                                print(f"Warning: Could not rename backup file: {backup_error}")
                        
                        # Update image model
                        image.filename = new_value
                        image.filepath = new_path
                        
                        self.statusBar().showMessage(f"Renamed file to {new_value}")
                    except Exception as e:
                        QMessageBox.critical(
                            self,
                            "Rename Failed",
                            f"Failed to rename file: {str(e)}"
                        )
                        # Revert to original filename
                        item.setText(image.filename)
                return
            
            # Determine which field was edited and save to file
            metadata = {}
            field_name = None
            gps_date_updated = False
            
            if col == 2:  # TZ Offset
                field_name = 'tz_offset'
                metadata = self.update_image_field(image, field_name, new_value)
                if '_gps_date_updated' in metadata:
                    gps_date_updated = metadata.pop('_gps_date_updated')
            elif col == 3:  # GPS Coordinates
                # Parse GPS coordinates in various formats or empty to clear
                if new_value.strip():
                    try:
                        # Remove degree symbols
                        coord_str = new_value.replace('°', '')
                        
                        # Split by comma
                        parts = coord_str.split(',')
                        if len(parts) == 2:
                            # Parse latitude (may have N/S suffix)
                            lat_str = parts[0].strip()
                            lat_multiplier = 1
                            if lat_str.endswith((' N', ' S')):
                                lat_multiplier = 1 if lat_str.endswith('N') else -1
                                lat_str = lat_str[:-2].strip()
                            lat = float(lat_str) * lat_multiplier
                            
                            # Parse longitude (may have E/W suffix)
                            lon_str = parts[1].strip()
                            lon_multiplier = 1
                            if lon_str.endswith((' E', ' W')):
                                lon_multiplier = 1 if lon_str.endswith('E') else -1
                                lon_str = lon_str[:-2].strip()
                            lon = float(lon_str) * lon_multiplier
                            
                            # Validate ranges
                            if -90 <= lat <= 90 and -180 <= lon <= 180:
                                metadata['EXIF:GPSLatitude'] = str(lat)
                                metadata['EXIF:GPSLongitude'] = str(lon)
                                
                                # Update image model
                                image.gps_latitude = lat
                                image.gps_longitude = lon
                            else:
                                QMessageBox.warning(
                                    self,
                                    "Invalid Coordinates",
                                    "Latitude must be between -90 and 90, Longitude between -180 and 180."
                                )
                                return
                        else:
                            QMessageBox.warning(
                                self,
                                "Invalid Format",
                                "GPS coordinates must be in format: latitude, longitude (e.g., 48.856614, 2.352222 or 48.856614° N, 2.352222° E)"
                            )
                            return
                    except ValueError:
                        QMessageBox.warning(
                            self,
                            "Invalid Format",
                            "GPS coordinates must be numeric values (e.g., 48.856614, 2.352222)"
                        )
                        return
                else:
                    # Clear GPS coordinates
                    metadata['EXIF:GPSLatitude'] = ''
                    metadata['EXIF:GPSLongitude'] = ''
                    image.gps_latitude = None
                    image.gps_longitude = None
                
                # Write metadata
                try:
                    self.exiftool_service.write_metadata([image.filepath], metadata)
                    # Update map to reflect changes
                    self.update_all_images_on_map()
                    self.statusBar().showMessage(f"Updated GPS coordinates for {image.filename}")
                except Exception as e:
                    show_exiftool_error(
                        "Error Updating GPS Coordinates",
                        "Failed to update GPS coordinates:",
                        str(e),
                        self
                    )
                return  # GPS coordinates handled separately
            elif col == 4:  # City
                field_name = 'city'
                metadata = self.update_image_field(image, field_name, new_value)
            elif col == 5:  # Sublocation
                field_name = 'sublocation'
                metadata = self.update_image_field(image, field_name, new_value)
            elif col == 6:  # Headline
                field_name = 'headline'
                metadata = self.update_image_field(image, field_name, new_value)
            elif col == 7:  # Camera Model
                field_name = 'camera_model'
                metadata = self.update_image_field(image, field_name, new_value)
            elif col == 11:  # Keywords
                field_name = 'keywords'
                metadata = self.update_image_field(image, field_name, new_value)
            else:
                # Other columns are handled by delegates (dates, country) or are not editable
                return
            
            # Write to file
            try:
                self.exiftool_service.write_metadata([image.filepath], metadata)
                
                # Update image metadata cache
                if not image.metadata:
                    image.metadata = {}
                for tag, value in metadata.items():
                    image.metadata[tag] = value
                
                # If GPS date was updated, refresh the GPS date column display
                if gps_date_updated:
                    gps_date_col = self._get_column_for_field('gps_date')
                    if gps_date_col is not None:
                        gps_item = self.table.item(row, gps_date_col)
                        if gps_item and image.gps_date:
                            gps_item.setText(image.gps_date.strftime('%Y-%m-%d %H:%M:%S'))
                
                self.statusBar().showMessage(f"Updated {field_name.replace('_', ' ')} for {image.filename}")
            except Exception as e:
                self.statusBar().showMessage(f"Error updating {field_name}: {e}")
                # Revert the change in the UI
                if field_name == 'keywords':
                    old_value = '; '.join(image.keywords) if image.keywords else ""
                else:
                    old_value = getattr(image, field_name, "")
                item.setText(old_value or "")
        
        finally:
            self.table.blockSignals(False)
    
    def display_image(self, image: ImageModel):
        """
        Display an image in the viewer
        
        Args:
            image: ImageModel to display
        """
        self.current_image = image
        
        try:
            # Load image using PIL
            pil_image = Image.open(image.filepath)

            # Get app settings and auto-rotate if enabled
            app_settings = Config.get_app_settings()
            if app_settings.get('auto_rotate_images', False):
                orientation = image.metadata.get('EXIF:Orientation') if image.metadata else None
                if orientation and orientation != 1:
                    pil_image = ImageOps.exif_transpose(pil_image)
            
            # Convert to RGB if necessary
            if pil_image.mode != 'RGB':
                pil_image = pil_image.convert('RGB')
            
            # Downscale to ~2x the viewer size (HiDPI friendly) before building
            # the pixmap - avoids carrying the full-resolution image around and
            # a full-size PNG re-encode on every selection (was the main cause
            # of the noticeable delay when clicking photos, see issue #38)
            viewport = self.scroll_area.viewport().size()
            max_dimension = max(
                int(max(viewport.width(), viewport.height()) * 2 * self.devicePixelRatioF()),
                1024
            )
            if max(pil_image.size) > max_dimension:
                pil_image.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
            
            # Build QImage directly from raw RGB bytes (no temp buffer / PNG round-trip)
            width, height = pil_image.size
            qimage = QImage(bytes(pil_image.tobytes()), width, height, width * 3, QImage.Format.Format_RGB888)
            self.current_pixmap = QPixmap.fromImage(qimage)
            
            # Scale and display the pixmap
            self._scale_and_display_image()

            # Close any open Content Credentials popup and (re)start C2PA
            # verification for the newly selected image.
            self._close_c2pa_popup()
            self._maybe_verify_c2pa(image)

            self.statusBar().showMessage(f"Displaying: {image.filename}")
            
        except Exception as e:
            self.current_pixmap = None
            self.image_viewer.setText(f"Error loading image:\n{str(e)}")
            self.statusBar().showMessage(f"Error loading {image.filename}")
    
    def _scale_and_display_image(self):
        """Scale the current pixmap to fit the viewer while maintaining aspect ratio"""
        if not self.current_pixmap or self.current_pixmap.isNull():
            return
        
        # Get available size in the scroll area
        available_size = self.scroll_area.viewport().size()
        max_width = max(available_size.width() - 20, 1)
        max_height = max(available_size.height() - 20, 1)
        
        # Scale pixmap to fit while maintaining aspect ratio
        scaled_pixmap = self.current_pixmap.scaled(
            max_width,
            max_height,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation
        )

        self.image_viewer.setPixmap(scaled_pixmap)

        # Position the Content Credentials badge over the image (shown when
        # the current image carries C2PA data, confirmed or provisional).
        self._layout_c2pa_badge()

    # ------------------------------------------------------------------
    # C2PA / Content Credentials
    # ------------------------------------------------------------------

    def _c2pa_badge_enabled(self) -> bool:
        """User preference controlling the CR badge overlay."""
        return Config.get_app_settings().get('c2pa_badge_enabled', True)

    def _has_provisional_c2pa(self, image: ImageModel) -> bool:
        """Cheap synchronous signal that the file likely carries C2PA data:
        ExifTool exposes C2PA JUMBF boxes under the JUMBF: tag group."""
        metadata = image.metadata or {}
        return any(key.startswith('JUMBF:') for key in metadata)

    def _maybe_verify_c2pa(self, image: ImageModel) -> None:
        """Start async C2PA verification if not already cached/pending."""
        if not C2paService.is_available():
            return
        filepath = image.filepath
        if self.c2pa_service.peek(filepath) is not None:
            return
        if filepath in self._c2pa_pending:
            return
        self._c2pa_pending.add(filepath)
        emitter = _C2paVerifyEmitter()
        emitter.finished.connect(self._on_c2pa_verified)
        self._c2pa_emitters.append(emitter)
        QThreadPool.globalInstance().start(
            _C2paVerifyTask(self.c2pa_service, filepath, emitter)
        )

    def _on_c2pa_verified(self, filepath: Path, report: C2paReport) -> None:
        """Main-thread callback when async verification completes."""
        sender = self.sender()
        if sender in self._c2pa_emitters:
            self._c2pa_emitters.remove(sender)
        self._c2pa_pending.discard(filepath)

        if self.current_image is not None and self.current_image.filepath == filepath:
            self._scale_and_display_image()
            # Refresh an open popup with the verified report
            if self._c2pa_popup is not None and self._c2pa_popup_anchor is not None:
                self._open_c2pa_popup(self._c2pa_popup_anchor)

    def _on_c2pa_badge_clicked(self) -> None:
        """Open the Content Credentials popup just below the CR badge."""
        if self.c2pa_badge is None:
            return
        anchor = self.c2pa_badge.mapToGlobal(
            QPoint(0, self.c2pa_badge.height() + 4)
        )
        self._open_c2pa_popup(anchor)

    def _layout_c2pa_badge(self) -> None:
        """Show/position the CR badge over the top-left of the displayed image.

        The badge is shown when the current image carries C2PA data: either
        confirmed by verification, or provisionally by the presence of JUMBF
        tags read by ExifTool (verification then runs asynchronously and
        refreshes the display when it completes).
        """
        badge = self.c2pa_badge
        if badge is None:
            return
        pixmap = self.image_viewer.pixmap()
        image = self.current_image
        show = False
        if (
            image is not None
            and pixmap is not None
            and not pixmap.isNull()
            and self._c2pa_badge_enabled()
        ):
            report = self.c2pa_service.peek(image.filepath)
            if report is not None:
                show = report.present
            else:
                show = self._has_provisional_c2pa(image)
                self._maybe_verify_c2pa(image)
        if not show:
            badge.hide()
            return
        offset_x = (self.image_viewer.width() - pixmap.width()) // 2
        offset_y = (self.image_viewer.height() - pixmap.height()) // 2
        badge.move(offset_x + BADGE_MARGIN_CSS, offset_y + BADGE_MARGIN_CSS)
        badge.show()
        badge.raise_()

    def _open_c2pa_popup(self, anchor: QPoint) -> None:
        """Open the Content Credentials popup anchored at *anchor* (global)."""
        self._close_c2pa_popup()
        report = C2paReport()
        if self.current_image is not None:
            report = self.c2pa_service.peek(self.current_image.filepath) or C2paReport()
        popup = ContentCredentialsPopup(report, self)
        popup.show_at(anchor)
        self._c2pa_popup = popup
        self._c2pa_popup_anchor = anchor

    def _close_c2pa_popup(self) -> None:
        if self._c2pa_popup is not None:
            self._c2pa_popup.close()
            self._c2pa_popup.deleteLater()
            self._c2pa_popup = None
            self._c2pa_popup_anchor = None

    def refresh_c2pa_state(self) -> None:
        """Re-check C2PA state for the current image (after metadata edits
        which may have invalidated signatures)."""
        if self.current_image is None:
            return
        self.c2pa_service.invalidate(self.current_image.filepath)
        self._c2pa_pending.discard(self.current_image.filepath)
        self._maybe_verify_c2pa(self.current_image)
        self._scale_and_display_image()

    def show_context_menu(self, position):
        """
        Show context menu for the table
        
        Args:
            position: Position where the context menu should appear
        """
        # Check if any rows are selected
        selected_rows = self.table.selectionModel().selectedRows()
        
        if not selected_rows:
            return
        
        # Create context menu
        menu = QMenu(self)
        
        edit_action = QAction("Edit Metadata", self)
        edit_action.triggered.connect(self.edit_metadata)
        menu.addAction(edit_action)
        
        # Add quick edit action for multiple selections
        if len(selected_rows) >= 2:
            menu.addSeparator()
            quick_edit_action = QAction("Quick Edit (Basic Fields)", self)
            quick_edit_action.triggered.connect(self.quick_edit_metadata)
            menu.addAction(quick_edit_action)

        menu.addSeparator()
        
        # Date/Time Shift
        date_time_shift_action = QAction("Date/Time Shift...", self)
        date_time_shift_action.triggered.connect(self._date_time_shift)
        menu.addAction(date_time_shift_action)
        
        # Show menu at cursor position
        menu.exec(self.table.viewport().mapToGlobal(position))
    
    def on_table_double_click(self, item: QTableWidgetItem):
        """
        Handle double-click on table - open metadata editor only for Filename column
        
        Args:
            item: The clicked table item
        """
        # Only open Edit Metadata dialog if double-clicking on Filename column (column 0)
        if item and item.column() == 0:
            self.edit_metadata()
    
    def edit_metadata(self):
        """Open metadata editor for selected images"""
        selected_rows = self.table.selectionModel().selectedRows()
        
        if not selected_rows:
            return
        
        # Get selected images
        selected_images = []
        for row in selected_rows:
            item = self.table.item(row.row(), 0)
            if item:
                image = item.data(Qt.ItemDataRole.UserRole)
                if image:
                    selected_images.append(image)
        
        if not selected_images:
            return
        
        # Get file paths
        filepaths = [img.filepath for img in selected_images]
        
        # Open metadata editor
        editor = MetadataEditor(filepaths, self.exiftool_service, self)
        result = editor.exec()
        
        # Reload images if changes were applied
        if result == QDialog.DialogCode.Accepted:
            self.reload_images(filepaths)
    
    def update_image_field(self, image: ImageModel, field_name: str, new_value: str) -> dict:
        """
        Update a single field for an image and return the metadata dict to write.
        This centralizes all field update logic in one place.
        
        Args:
            image: The image to update
            field_name: Field name ('tz_offset', 'country', 'city', 'headline', 'sublocation', 'camera_model', 'keywords')
            new_value: New value for the field
            
        Returns:
            Dictionary of metadata tags to write to file
            Special key '_country_info' contains country name/code for keyword updates
            Special key '_gps_date_updated' indicates GPS date was recalculated
        """
        metadata = {}
        
        if field_name == 'tz_offset':
            if new_value:
                try:
                    # Parse "+05:00" or "-04:30" format
                    sign = 1 if new_value[0] == '+' else -1
                    hours = int(new_value[1:3])
                    minutes = int(new_value[4:6])
                    tz_offset_hours = sign * (hours + minutes / 60.0)
                    
                    metadata['EXIF:TimeZoneOffset'] = str(tz_offset_hours)
                    metadata['EXIF:OffsetTime'] = new_value
                    metadata['EXIF:OffsetTimeOriginal'] = new_value
                    metadata['EXIF:OffsetTimeDigitized'] = new_value
                    
                    # Update XMP date tags with timezone offset
                    if image.taken_date:
                        taken_date_str = image.taken_date.strftime('%Y:%m:%d %H:%M:%S')
                        metadata['XMP-exif:DateTimeOriginal'] = taken_date_str + new_value
                    
                    if image.created_date:
                        created_date_str = image.created_date.strftime('%Y:%m:%d %H:%M:%S')
                        metadata['XMP-exif:DateTimeDigitized'] = created_date_str + new_value
                    
                    # Recalculate GPS Date to UTC if both taken_date and gps_date exist
                    if image.taken_date and image.gps_date:
                        from datetime import timedelta
                        offset_seconds = sign * (hours * 3600 + minutes * 60)
                        gps_utc = image.taken_date - timedelta(seconds=offset_seconds)
                        
                        metadata['EXIF:GPSDateStamp'] = gps_utc.strftime('%Y:%m:%d')
                        metadata['EXIF:GPSTimeStamp'] = gps_utc.strftime('%H:%M:%S')
                        metadata['_gps_date_updated'] = True  # Flag for special handling
                        image.gps_date = gps_utc
                    
                    image.tz_offset = new_value
                except (ValueError, IndexError):
                    pass
        
        elif field_name == 'country' or field_name == 'country_code':
            if new_value:
                from .table_delegates import CountryDelegate
                
                # Create lookup dictionaries for efficient searches
                code_to_name = {code: name for code, name in CountryDelegate.COUNTRY_LIST}
                name_to_code = {name: code for code, name in CountryDelegate.COUNTRY_LIST}
                
                if field_name == 'country_code':
                    country_code = new_value
                    country_name = code_to_name.get(country_code)
                else:
                    country_name = new_value
                    country_code = name_to_code.get(country_name)
                
                if country_name and country_code:
                    metadata['XMP-photoshop:Country'] = country_name
                    metadata['IPTC:Country-PrimaryLocationName'] = country_name
                    metadata['XMP-iptcCore:CountryCode'] = country_code
                    metadata['IPTC:Country-PrimaryLocationCode'] = country_code
                    image.country = country_name  # Store country name, not code
                    
                    # Add country to keywords
                    keywords_list = list(image.keywords) if image.keywords else []
                    if country_code and country_code not in keywords_list:
                        keywords_list.append(country_code)
                    if country_name and country_name not in keywords_list:
                        keywords_list.append(country_name)
                    
                    # Update keywords in metadata
                    if keywords_list:
                        keywords_str = '*'.join(keywords_list)
                        metadata['IPTC:Keywords'] = keywords_str
                        metadata['XMP-dc:Subject'] = keywords_str
                        image.keywords = keywords_list
                    
                    # Return country info for backward compatibility
                    metadata['_country_info'] = {'name': country_name, 'code': country_code}
                    
        elif field_name == 'city':
            metadata['IPTC:City'] = new_value
            metadata['XMP-photoshop:City'] = new_value
            image.city = new_value if new_value else None
        
        elif field_name == 'sublocation':
            metadata['IPTC:Sub-location'] = new_value
            metadata['XMP-iptcCore:Location'] = new_value
            image.sublocation = new_value if new_value else None
        
        elif field_name == 'headline':
            metadata['IPTC:Headline'] = new_value
            metadata['XMP-photoshop:Headline'] = new_value
            image.headline = new_value if new_value else None
        
        elif field_name == 'camera_model':
            metadata['EXIF:Model'] = new_value
            image.camera_model = new_value if new_value else None
        
        elif field_name == 'keywords':
            # Parse semicolon-separated keywords (display format)
            keywords_list = [k.strip() for k in new_value.split(';') if k.strip()] if new_value else []
            if keywords_list:
                keywords_str = '*'.join(keywords_list)
                metadata['IPTC:Keywords'] = keywords_str
                metadata['XMP-dc:Subject'] = keywords_str
            else:
                metadata['IPTC:Keywords'] = ''
                metadata['XMP-dc:Subject'] = ''
            image.keywords = keywords_list
        
        return metadata
    
    def _get_column_for_field(self, field_name: str) -> Optional[int]:
        """Get column index for a field name"""
        field_to_column = {
            'tz_offset': 2,
            'country': 10,
            'city': 4,
            'sublocation': 5,
            'headline': 6,
            'camera_model': 7,
            'keywords': 11,
            'gps_date': 9
        }
        return field_to_column.get(field_name)
    
    def quick_edit_metadata(self):
        """Open quick edit dialog for selected images"""
        selected_rows = self.table.selectionModel().selectedRows()
        
        if len(selected_rows) < 2:
            QMessageBox.information(
                self,
                "Selection Required",
                "Please select at least 2 images for quick editing."
            )
            return
        
        # Get selected images
        selected_images = []
        for row in selected_rows:
            item = self.table.item(row.row(), 0)
            if item:
                image = item.data(Qt.ItemDataRole.UserRole)
                if image:
                    selected_images.append((row.row(), image))
        
        if not selected_images:
            return
        
        # Open quick edit dialog
        dialog = QuickEditDialog(len(selected_images), self)
        result = dialog.exec()
        
        if result == QDialog.DialogCode.Accepted:
            # Get values from dialog
            values = dialog.get_values()
            
            # Filter out empty values
            fields_to_update = {
                'tz_offset': values.get('tz_offset', '').strip(),
                'country': values.get('country', '').strip(),
                'city': values.get('city', '').strip(),
                'headline': values.get('headline', '').strip()
            }
            fields_to_update = {k: v for k, v in fields_to_update.items() if v}
            
            if not fields_to_update:
                return
            
            try:
                # Update each image using centralized logic
                for row, image in selected_images:
                    all_metadata = {}
                    country_info = None
                    gps_date_updated = False
                    
                    # Process each field using centralized update logic
                    for field_name, field_value in fields_to_update.items():
                        metadata = self.update_image_field(image, field_name, field_value)
                        
                        # Extract special flags
                        if '_country_info' in metadata:
                            country_info = metadata.pop('_country_info')
                        if '_gps_date_updated' in metadata:
                            gps_date_updated = metadata.pop('_gps_date_updated')
                        
                        all_metadata.update(metadata)
                    
                    # Write metadata for this image
                    if all_metadata:
                        self.exiftool_service.write_metadata([image.filepath], all_metadata)
                        
                        # Handle Composite:GPSDateTime if GPS date was updated
                        if gps_date_updated:
                            try:
                                file_metadata = self.exiftool_service.read_metadata(image.filepath)
                                composite_gps = file_metadata.get('Composite:GPSDateTime')
                                if composite_gps:
                                    self.exiftool_service.write_metadata(
                                        [image.filepath],
                                        {'XMP-exif:GPSDateTime': composite_gps}
                                    )
                            except Exception:
                                pass
                        
                        # Update keywords with country if country was set
                        if country_info:
                            self.update_keywords_with_country(
                                row,
                                country_info['name'],
                                country_info['code']
                            )
                
                # Update UI
                self.table.blockSignals(True)
                for row, image in selected_images:
                    for field_name, field_value in fields_to_update.items():
                        col = self._get_column_for_field(field_name)
                        if col is not None:
                            item = self.table.item(row, col)
                            if item:
                                item.setText(field_value)
                    
                    # Update GPS Date display if it was recalculated
                    if 'tz_offset' in fields_to_update and image.gps_date:
                        gps_date_col = self._get_column_for_field('gps_date')
                        gps_date_item = self.table.item(row, gps_date_col)
                        if gps_date_item:
                            gps_date_item.setText(format_date(image.gps_date))
                
                self.table.blockSignals(False)
                
                QMessageBox.information(
                    self,
                    "Success",
                    f"Metadata updated for {len(selected_images)} image(s)."
                )
                
                self.statusBar().showMessage(
                    f"Batch updated metadata for {len(selected_images)} image(s)"
                )
                
            except Exception as e:
                show_exiftool_error(
                    "Error Updating Metadata",
                    "Failed to update metadata:",
                    str(e),
                    self
                )
    
    def update_all_images_on_map(self):
        """Update map with markers for all images, highlighting selected ones"""
        selected_rows = self.table.selectionModel().selectedRows()
        selected_filenames = set()
        
        for row in selected_rows:
            item = self.table.item(row.row(), 0)
            if item:
                image = item.data(Qt.ItemDataRole.UserRole)
                if image:
                    selected_filenames.add(image.filename)
        
        # Create markers for all images with GPS coordinates
        markers = []
        for image in self.images:
            if image.gps_latitude is not None and image.gps_longitude is not None:
                is_selected = image.filename in selected_filenames
                markers.append((
                    image.gps_latitude,
                    image.gps_longitude,
                    image.filename,
                    is_selected,
                    str(image.filepath)  # Add filepath for thumbnail generation
                ))
        
        # Update map with markers
        # Pass has_active_selection=True if user has selected any photos (even without geolocation)
        has_active_selection = len(selected_filenames) > 0
        self.map_panel.map_widget.update_markers(markers, has_active_selection)
    
    def on_map_clicked(self, lat: float, lng: float):
        """Handle map click - enable update button only if images are selected"""
        selected_rows = self.table.selectionModel().selectedRows()
        # Only enable update button if there are selected images
        if selected_rows:
            self.map_panel.enable_update_coords_action(True)
        else:
            self.map_panel.enable_update_coords_action(False)
    
    def set_marker_from_selected_image(self):
        """Set active marker from the selected image's GPS coordinates"""
        selected_rows = self.table.selectionModel().selectedRows()
        
        if len(selected_rows) != 1:
            QMessageBox.warning(
                self,
                "Selection Error",
                "Please select exactly one image with GPS coordinates."
            )
            return
        
        item = self.table.item(selected_rows[0].row(), 0)
        if item:
            image = item.data(Qt.ItemDataRole.UserRole)
            if image and image.gps_latitude is not None and image.gps_longitude is not None:
                self.map_panel.map_widget.set_active_marker(
                    image.gps_latitude,
                    image.gps_longitude
                )
                # Update the info label with the coordinates
                self.map_panel.info_label.setText(
                    f"Active: {image.gps_latitude:.6f}°, {image.gps_longitude:.6f}°"
                )
                self.map_panel.enable_update_coords_action(True)
                self.statusBar().showMessage(
                    f"Active marker set from {image.filename}: "
                    f"{image.gps_latitude:.6f}°, {image.gps_longitude:.6f}°"
                )
            else:
                QMessageBox.warning(
                    self,
                    "No GPS Data",
                    "Selected image does not have GPS coordinates."
                )
    
    def update_selected_images_gps(self):
        """Update selected images with GPS coordinates from active marker"""
        active_marker = self.map_panel.map_widget.get_active_marker()
        
        if not active_marker:
            QMessageBox.warning(
                self,
                "No Active Marker",
                "Please click on the map to set an active marker first."
            )
            return
        
        selected_rows = self.table.selectionModel().selectedRows()
        
        if not selected_rows:
            QMessageBox.warning(
                self,
                "No Selection",
                "Please select one or more images to update."
            )
            return
        
        # Get selected images
        selected_images = []
        for row in selected_rows:
            item = self.table.item(row.row(), 0)
            if item:
                image = item.data(Qt.ItemDataRole.UserRole)
                if image:
                    selected_images.append(image)
        
        if not selected_images:
            return
        
        # Confirm action
        lat, lon = active_marker
        result = QMessageBox.question(
            self,
            "Update GPS Coordinates",
            f"Update GPS coordinates for {len(selected_images)} image(s) to:\n"
            f"Latitude: {lat:.6f}°\n"
            f"Longitude: {lon:.6f}°\n\n"
            f"This will modify the EXIF/XMP metadata of the selected images.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        
        if result != QMessageBox.StandardButton.Yes:
            return
        
        # Prepare GPS metadata with absolute values and explicit Ref tags
        metadata = {
            'GPSLatitude': str(abs(lat)),
            'GPSLatitudeRef': 'N' if lat >= 0 else 'S',
            'GPSLongitude': str(abs(lon)),
            'GPSLongitudeRef': 'E' if lon >= 0 else 'W',
        }
        
        # Initialize geocoding info as None
        geocoding_info = None
        
        # Check if reverse geocoding is enabled
        if self.map_panel.is_reverse_geocoding_enabled():
            # Perform reverse geocoding
            self.statusBar().showMessage("Performing reverse geocoding...")
            geocoding_result = self.reverse_geocoding_service.reverse_geocode(lat, lon)
            
            if geocoding_result:
                # Show dialog with results
                dialog = GeocodingDialog(
                    geocoding_result.country,
                    geocoding_result.city,
                    len(selected_images),
                    country_code=geocoding_result.country_code,  # Pass 3-letter ISO code
                    parent=self
                )
                
                if dialog.exec() == QDialog.DialogCode.Accepted:
                    # Get edited values
                    country, country_code, city = dialog.get_values()
                    
                    # Add location metadata if provided
                    if country:
                        metadata['XMP-photoshop:Country'] = country
                        metadata['IPTC:Country-PrimaryLocationName'] = country
                    
                    if country_code:
                        metadata['XMP-iptcCore:CountryCode'] = country_code
                        metadata['IPTC:Country-PrimaryLocationCode'] = country_code
                    
                    if city:
                        metadata['XMP-photoshop:City'] = city
                        metadata['IPTC:City'] = city
                    
                    # Store the country/city info to apply keywords later
                    geocoding_info = {
                        'country': country,
                        'country_code': country_code,
                        'city': city
                    }
                else:
                    # User cancelled the geocoding dialog
                    self.statusBar().showMessage("GPS update cancelled")
                    return
            else:
                # Reverse geocoding failed, ask user if they want to continue
                result = QMessageBox.question(
                    self,
                    "Reverse Geocoding Failed",
                    "Reverse geocoding failed to retrieve location information.\n\n"
                    "Do you want to continue updating GPS coordinates only?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                )
                
                if result != QMessageBox.StandardButton.Yes:
                    self.statusBar().showMessage("GPS update cancelled")
                    return
        
        # Update metadata
        try:
            # Check if we have geocoding info with keywords to update
            if geocoding_info is not None:
                country = geocoding_info.get('country')
                country_code = geocoding_info.get('country_code')
                
                # Update each image individually to handle keywords properly
                for image in selected_images:
                    # Start with base GPS metadata
                    image_metadata = metadata.copy()
                    
                    # Add keywords with country information if country data exists
                    if country and country_code:
                        # Use centralized update logic
                        country_metadata = self.update_image_field(image, 'country_code', country_code)
                        # Merge country metadata into image_metadata
                        image_metadata.update({k: v for k, v in country_metadata.items() if not k.startswith('_')})
                    
                    # Write metadata for this image
                    self.exiftool_service.write_metadata([image.filepath], image_metadata)
            else:
                # No geocoding or no keywords to update, write all at once
                filepaths = [img.filepath for img in selected_images]
                self.exiftool_service.write_metadata(filepaths, metadata)
            
            QMessageBox.information(
                self,
                "Success",
                f"GPS coordinates updated for {len(selected_images)} image(s)."
            )
            
            # Reload images
            self.reload_images([img.filepath for img in selected_images])
            
        except Exception as e:
            show_exiftool_error(
                "Error Updating GPS Coordinates",
                "Failed to update GPS coordinates:",
                str(e),
                self
            )
    
    def repair_selected_images_metadata(self):
        """Repair/fix metadata for selected images"""
        selected_rows = self.table.selectionModel().selectedRows()
        
        if not selected_rows:
            QMessageBox.information(
                self,
                "No Selection",
                "Please select one or more images to repair metadata."
            )
            return
        
        # Confirm with user
        reply = QMessageBox.question(
            self,
            "Confirm Repair",
            f"This will repair metadata for {len(selected_rows)} selected image(s).\n\n"
            "The repair process will:\n"
            "- Remove all metadata\n"
            "- Copy it back from the original\n"
            "- Fix any corrupted structures\n"
            "- Preserve ICC profiles\n\n"
            "This operation cannot be undone. Continue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        
        if reply != QMessageBox.StandardButton.Yes:
            return
        
        # Get selected images
        selected_images = []
        filepaths = []
        for row in selected_rows:
            item = self.table.item(row.row(), 0)
            if item:
                image = item.data(Qt.ItemDataRole.UserRole)
                if image:
                    selected_images.append(image)
                    filepaths.append(image.filepath)
        
        if not filepaths:
            return
        
        try:
            self.statusBar().showMessage(f"Repairing metadata for {len(filepaths)} image(s)...")
            
            # Repair metadata
            self.exiftool_service.repair_metadata(filepaths)
            
            QMessageBox.information(
                self,
                "Success",
                f"Metadata repaired successfully for {len(filepaths)} image(s)."
            )
            
            # Reload images
            self.reload_images(filepaths)
            
        except Exception as e:
            show_exiftool_error(
                "Error Repairing Metadata",
                "Failed to repair metadata:",
                str(e),
                self
            )
    
    def set_taken_date_from_creation(self):
        """Set Taken Date from file creation date for selected images"""
        selected_rows = self.table.selectionModel().selectedRows()
        
        if not selected_rows:
            QMessageBox.information(
                self,
                "No Selection",
                "Please select one or more images to set Taken Date."
            )
            return
        
        # Get selected images without Taken Date
        images_to_update = []
        filepaths = []
        for row in selected_rows:
            item = self.table.item(row.row(), 0)
            if item:
                image = item.data(Qt.ItemDataRole.UserRole)
                if image and not image.taken_date and image.creation_date:
                    images_to_update.append(image)
                    filepaths.append(image.filepath)
        
        if not filepaths:
            QMessageBox.information(
                self,
                "No Images to Update",
                "All selected images already have Taken Date or no file creation date available."
            )
            return
        
        # Confirm with user
        reply = QMessageBox.question(
            self,
            "Confirm Set Taken Date",
            f"Set Taken Date from file creation date for {len(filepaths)} image(s)?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        
        if reply != QMessageBox.StandardButton.Yes:
            return
        
        try:
            self.statusBar().showMessage(f"Setting Taken Date for {len(filepaths)} image(s)...")
            
            # Write Taken Date for each image
            for image in images_to_update:
                taken_date_str = image.creation_date.strftime('%Y:%m:%d %H:%M:%S')
                # Concatenate timezone offset to XMP tag if available
                tz_offset = image.tz_offset or ""
                xmp_date_str = taken_date_str + tz_offset if tz_offset else taken_date_str
                metadata = {
                    'EXIF:DateTimeOriginal': taken_date_str,
                    'XMP-exif:DateTimeOriginal': xmp_date_str
                }
                self.exiftool_service.write_metadata([image.filepath], metadata)
            
            QMessageBox.information(
                self,
                "Success",
                f"Taken Date set successfully for {len(filepaths)} image(s)."
            )
            
            # Reload images
            self.reload_images(filepaths)
            
        except Exception as e:
            show_exiftool_error(
                "Error Setting Taken Date",
                "Failed to set Taken Date:",
                str(e),
                self
            )
    
    def set_gps_date_from_taken(self):
        """Set GPS Date from Taken Date for selected images"""
        selected_rows = self.table.selectionModel().selectedRows()
        
        if not selected_rows:
            QMessageBox.information(
                self,
                "No Selection",
                "Please select one or more images to set GPS Date."
            )
            return
        
        # Get selected images with Taken Date but without GPS Date
        images_to_update = []
        filepaths = []
        for row in selected_rows:
            item = self.table.item(row.row(), 0)
            if item:
                image = item.data(Qt.ItemDataRole.UserRole)
                if image and image.taken_date and not image.gps_date:
                    images_to_update.append(image)
                    filepaths.append(image.filepath)
        
        if not filepaths:
            QMessageBox.information(
                self,
                "No Images to Update",
                "All selected images already have GPS Date or no Taken Date available."
            )
            return
        
        # Confirm with user
        reply = QMessageBox.question(
            self,
            "Confirm Set GPS Date",
            f"Set GPS Date from Taken Date for {len(filepaths)} image(s)?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        
        if reply != QMessageBox.StandardButton.Yes:
            return
        
        try:
            self.statusBar().showMessage(f"Setting GPS Date for {len(filepaths)} image(s)...")
            
            # Write GPS Date for each image (convert to UTC)
            for image in images_to_update:
                # Convert Taken Date (local time) to UTC using TZ Offset
                if image.tz_offset:
                    # Parse offset string
                    try:
                        from datetime import timedelta
                        sign = 1 if image.tz_offset[0] == '+' else -1
                        hours = int(image.tz_offset[1:3])
                        minutes = int(image.tz_offset[4:6])
                        offset_seconds = sign * (hours * 3600 + minutes * 60)
                        
                        # Convert to UTC by subtracting the offset
                        gps_utc = image.taken_date - timedelta(seconds=offset_seconds)
                    except (ValueError, IndexError):
                        # If offset parsing fails, use taken_date as-is
                        gps_utc = image.taken_date
                else:
                    # No offset, assume taken_date is already in UTC
                    gps_utc = image.taken_date
                
                gps_date_str = gps_utc.strftime('%Y:%m:%d')
                gps_time_str = gps_utc.strftime('%H:%M:%S')
                metadata = {
                    'EXIF:GPSDateStamp': gps_date_str,
                    'EXIF:GPSTimeStamp': gps_time_str
                }
                self.exiftool_service.write_metadata([image.filepath], metadata)
                
                # Read Composite:GPSDateTime and write to XMP-exif:GPSDateTime
                try:
                    file_metadata = self.exiftool_service.read_metadata(image.filepath)
                    composite_gps = file_metadata.get('Composite:GPSDateTime')
                    if composite_gps:
                        self.exiftool_service.write_metadata(
                            [image.filepath],
                            {'XMP-exif:GPSDateTime': composite_gps}
                        )
                except Exception:
                    pass  # Silently ignore if composite read/write fails
            
            QMessageBox.information(
                self,
                "Success",
                f"GPS Date set successfully for {len(filepaths)} image(s)."
            )
            
            # Reload images
            self.reload_images(filepaths)
            
        except Exception as e:
            show_exiftool_error(
                "Error Setting GPS Date",
                "Failed to set GPS Date:",
                str(e),
                self
            )
    
    def eventFilter(self, obj, event):
        """Event filter to handle Delete/Backspace keys in table"""
        if obj == self.table and event.type() == QEvent.Type.KeyPress:
            key_event = event
            if key_event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
                # Get current item
                current_item = self.table.currentItem()
                if current_item:
                    col = current_item.column()
                    # Allow deletion for editable columns: Taken Date (1), TZ Offset (2), GPS Coordinates (3), City (4), Sublocation (5),
                    # Headline (6), Camera Model (7), GPS Date (9), Country (10), Keywords (11), Created Date (12)
                    if col in (1, 2, 3, 4, 5, 6, 7, 9, 10, 11, 12):
                        row = current_item.row()
                        filename_item = self.table.item(row, 0)
                        if filename_item:
                            image = filename_item.data(Qt.ItemDataRole.UserRole)
                            if image:
                                # Clear the value
                                current_item.setText("")
                                
                                # Determine which metadata tags to clear
                                tags_to_clear = []
                                field_name = None
                                
                                if col == 1:  # Taken Date
                                    tags_to_clear = ['EXIF:DateTimeOriginal', 'XMP-exif:DateTimeOriginal']
                                    field_name = 'taken_date'
                                elif col == 2:  # TZ Offset
                                    tags_to_clear = [
                                        'EXIF:TimeZoneOffset',
                                        'EXIF:OffsetTime',
                                        'EXIF:OffsetTimeOriginal',
                                        'EXIF:OffsetTimeDigitized'
                                    ]
                                    field_name = 'tz_offset'
                                elif col == 3:  # GPS Coordinates
                                    tags_to_clear = [
                                        'EXIF:GPSLatitude',
                                        'EXIF:GPSLongitude',
                                        'EXIF:GPSLatitudeRef',
                                        'EXIF:GPSLongitudeRef'
                                    ]
                                    field_name = 'gps_coordinates'
                                elif col == 4:  # City
                                    tags_to_clear = ['IPTC:City', 'XMP-photoshop:City']
                                    field_name = 'city'
                                elif col == 5:  # Sublocation
                                    tags_to_clear = ['IPTC:Sub-location', 'XMP-iptcCore:Location']
                                    field_name = 'sublocation'
                                elif col == 6:  # Headline
                                    tags_to_clear = ['IPTC:Headline', 'XMP-photoshop:Headline']
                                    field_name = 'headline'
                                elif col == 7:  # Camera Model
                                    tags_to_clear = ['EXIF:Model']
                                    field_name = 'camera_model'
                                elif col == 9:  # GPS Date
                                    tags_to_clear = ['EXIF:GPSDateStamp', 'EXIF:GPSTimeStamp']
                                    field_name = 'gps_date'
                                elif col == 10:  # Country
                                    tags_to_clear = [
                                        'XMP-photoshop:Country',
                                        'IPTC:Country-PrimaryLocationName',
                                        'XMP-iptcCore:CountryCode',
                                        'IPTC:Country-PrimaryLocationCode'
                                    ]
                                    field_name = 'country'
                                elif col == 11:  # Keywords
                                    tags_to_clear = ['IPTC:Keywords', 'XMP-dc:Subject']
                                    field_name = 'keywords'
                                elif col == 12:  # Created Date
                                    tags_to_clear = ['EXIF:CreateDate', 'XMP-exif:DateTimeDigitized']
                                    field_name = 'created_date'
                                else:
                                    return super().eventFilter(obj, event)
                                
                                # Clear from file
                                try:
                                    for tag in tags_to_clear:
                                        self.exiftool_service.delete_tag([image.filepath], tag)
                                    
                                    # Update image model
                                    if field_name == 'keywords':
                                        # For keywords, set to empty list
                                        image.keywords = []
                                    elif field_name == 'gps_coordinates':
                                        # For GPS coordinates, clear both lat and lon
                                        image.gps_latitude = None
                                        image.gps_longitude = None
                                        # Update map to remove marker
                                        self.update_all_images_on_map()
                                    else:
                                        setattr(image, field_name, None)
                                    
                                    for tag in tags_to_clear:
                                        if tag in image.metadata:
                                            del image.metadata[tag]
                                    
                                    self.statusBar().showMessage(f"Cleared {field_name.replace('_', ' ')} for {image.filename}")
                                except Exception as e:
                                    self.statusBar().showMessage(f"Error clearing {field_name}: {e}")
                                
                                return True  # Event handled
        
        # Handle resize events on the viewer label to reposition the Content
        # Credentials badge: the label is resized after the pixmap changes and
        # after panel/splitter resizes, so this keeps the badge glued to the
        # image's top-left corner.
        if (
            hasattr(self, "image_viewer")
            and obj is self.image_viewer
            and event.type() == QEvent.Type.Resize
        ):
            self._layout_c2pa_badge()

        # Handle resize events for the scroll area to rescale the image
        if hasattr(self, 'scroll_area') and obj == self.scroll_area and event.type() == QEvent.Type.Resize:
            # Debounce resize events - only rescale after resizing has stopped for 150ms
            self.resize_timer.stop()
            self.resize_timer.start(150)
        
        return super().eventFilter(obj, event)
    
    def reload_images(self, changed_files: Optional[List[Path]] = None):
        """Reload images after metadata changes
        
        Args:
            changed_files: Optional list of file paths whose metadata was
                modified. When provided, only these files are re-read from
                disk (in one batched ExifTool call) and the table/map are
                refreshed in place - this avoids re-scanning the entire
                directory, which is slow on large folders.
        """
        self.statusBar().showMessage("Reloading images...")
        
        # Remember current selection
        selected_filenames = []
        selected_rows = self.table.selectionModel().selectedRows()
        for row in selected_rows:
            item = self.table.item(row.row(), 0)
            if item:
                image = item.data(Qt.ItemDataRole.UserRole)
                if image:
                    selected_filenames.append(image.filename)
        
        if changed_files:
            # Fast path: refresh only the changed files in place.
            # Table rows and selection are preserved (row count unchanged).
            try:
                metadata_by_file = self.exiftool_service.read_metadata_batch(changed_files)
            except ExifToolError as e:
                print(f"Warning: Could not re-read changed files: {e}")
                metadata_by_file = {}
            
            for image in self.images:
                metadata = metadata_by_file.get(image.filepath)
                if metadata is not None:
                    image.update_metadata(metadata)
            
            # Refresh table cells and map (selection is preserved by setItem)
            self.populate_table()
            self.update_all_images_on_map()
        else:
            # Full rescan (e.g. after rename, file add/delete)
            self.load_images()
            
            # Restore selection
            if selected_filenames:
                for row in range(self.table.rowCount()):
                    item = self.table.item(row, 0)
                    if item:
                        image = item.data(Qt.ItemDataRole.UserRole)
                        if image and image.filename in selected_filenames:
                            self.table.selectRow(row)

        # Edits may have invalidated C2PA signatures: re-verify.
        self.refresh_c2pa_state()

    def _create_recycle_bin_icon(self) -> QIcon:
        """Create a recycle bin icon for context menu"""
        # Create smaller pixmap for better alignment (16x16 is standard for menu icons)
        pixmap = QPixmap(16, 16)
        pixmap.fill(Qt.GlobalColor.transparent)
        
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        
        # Use dark grey color for professional look
        dark_grey = QColor(80, 80, 80)
        light_grey = QColor(120, 120, 120)
        
        # Draw trash can body
        painter.setPen(QPen(dark_grey, 1.5))
        painter.setBrush(light_grey)
        painter.drawRect(4, 7, 8, 7)
        
        # Draw trash can lid
        painter.drawRect(3, 5, 10, 2)
        
        # Draw handle on lid
        painter.setPen(QPen(dark_grey, 1.5))
        painter.drawLine(6, 3, 6, 5)
        painter.drawLine(10, 3, 10, 5)
        
        # Draw vertical lines on trash can body
        painter.setPen(QPen(dark_grey, 1))
        painter.drawLine(6, 8, 6, 13)
        painter.drawLine(8, 8, 8, 13)
        painter.drawLine(10, 8, 10, 13)
        
        painter.end()
        
        # Create icon from pixmap
        icon = QIcon(pixmap)
        return icon
    
    def _setup_header_buttons(self):
        """Setup header context menu for clearing columns"""
        header = self.table.horizontalHeader()
        
        # Enable context menu on header
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._show_header_context_menu)
    
    def _show_header_context_menu(self, pos: QPoint):
        """Show context menu when right-clicking on header"""
        header = self.table.horizontalHeader()
        logical_index = header.logicalIndexAt(pos)
        
        # Check if column is clearable
        if self.column_metadata_map.get(logical_index) is None:
            return
        
        # Check if there are selected images
        selected_rows = self.table.selectionModel().selectedRows()
        if not selected_rows:
            return
        
        # Create context menu
        menu = QMenu(self)
        
        # Ensure icons are visible in menu (some platforms hide them by default)
        menu.setToolTipsVisible(True)
        
        # Add clear action with icon
        recycle_icon = self._create_recycle_bin_icon()
        column_name = self.table.horizontalHeaderItem(logical_index).text()
        clear_action = QAction(recycle_icon, f"Clear '{column_name}' for selected images", self)
        clear_action.setIconVisibleInMenu(True)  # Explicitly enable icon
        clear_action.triggered.connect(lambda: self._clear_column_with_confirmation(logical_index))
        menu.addAction(clear_action)
        
        # Show menu at cursor position
        menu.exec(header.mapToGlobal(pos))
    
    def _clear_column_with_confirmation(self, column: int):
        """Clear column with confirmation dialog"""
        selected_rows = self.table.selectionModel().selectedRows()
        if not selected_rows:
            return
        
        column_name = self.table.horizontalHeaderItem(column).text()
        result = QMessageBox.question(
            self,
            "Clear Column",
            f"Clear '{column_name}' for {len(selected_rows)} selected image(s)?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        
        if result == QMessageBox.StandardButton.Yes:
            self._clear_column(column)
    
    def _clear_column(self, column: int):
        """Clear column content for selected images"""
        metadata_info = self.column_metadata_map.get(column)
        if metadata_info is None:
            return
        
        selected_rows = self.table.selectionModel().selectedRows()
        if not selected_rows:
            return
        
        tags_to_clear = metadata_info['tags']
        field_name = metadata_info['field']
        
        # Get selected images
        selected_images = []
        for row in selected_rows:
            item = self.table.item(row.row(), 0)
            if item:
                image = item.data(Qt.ItemDataRole.UserRole)
                if image:
                    selected_images.append((row.row(), image))
        
        if not selected_images:
            return
        
        try:
            # Delete tags from files
            filepaths = [img.filepath for _, img in selected_images]
            for tag in tags_to_clear:
                try:
                    self.exiftool_service.delete_tag(filepaths, tag)
                except Exception as e:
                    print(f"Warning: Could not delete tag {tag}: {e}")
            
            # Update UI and model
            self.table.blockSignals(True)
            for row, image in selected_images:
                # Clear the cell
                item = self.table.item(row, column)
                if item:
                    item.setText("")
                
                # Clear the model field
                if field_name == 'taken_date':
                    image.taken_date = None
                elif field_name == 'tz_offset':
                    image.tz_offset = None
                elif field_name == 'gps_coordinates':
                    image.gps_latitude = None
                    image.gps_longitude = None
                elif field_name == 'city':
                    image.city = None
                elif field_name == 'sublocation':
                    image.sublocation = None
                elif field_name == 'headline':
                    image.headline = None
                elif field_name == 'camera_model':
                    image.camera_model = None
                elif field_name == 'gps_date':
                    image.gps_date = None
                elif field_name == 'country':
                    image.country = None
                elif field_name == 'keywords':
                    image.keywords = []
                elif field_name == 'created_date':
                    image.created_date = None
            
            self.table.blockSignals(False)
            
            # Update map if GPS coordinates were cleared
            if field_name == 'gps_coordinates':
                self.update_all_images_on_map()
            
            column_name = self.table.horizontalHeaderItem(column).text()
            self.statusBar().showMessage(
                f"Cleared '{column_name}' for {len(selected_images)} image(s)"
            )
            
        except Exception as e:
            show_exiftool_error(
                "Error Clearing Column",
                "Failed to clear column:",
                str(e),
                self
            )
        
        self.statusBar().showMessage("Images reloaded")
    
    def _find_similar_photos(self):
        """Find and display similar photos using AI"""
        if not self.images:
            QMessageBox.information(
                self,
                "No Images",
                "No images loaded. Please load a directory with images first."
            )
            return
        
        # Get AI settings
        ai_settings = Config.get_ai_settings()
        threshold = ai_settings['similarity_threshold']
        
        # Show progress dialog
        progress = ProgressDialog("Finding Similar Photos", self)
        progress.set_status("Initializing AI model...")
        progress.set_indeterminate(True)
        progress.show()
        
        # Process events to show the dialog
        from PySide6.QtCore import QCoreApplication
        QCoreApplication.processEvents()
        
        try:
            # Get all image paths
            image_paths = [img.filepath for img in self.images]
            
            # Set determinate progress
            progress.set_indeterminate(False)
            
            # Compute similarity
            def progress_callback(current, total):
                if progress.is_cancelled():
                    return
                progress.set_progress(current, total)
                QCoreApplication.processEvents()
            
            similarity_groups = self.ai_service.compute_similarity(
                image_paths,
                threshold,
                progress_callback
            )
            
            # Close progress dialog
            progress.close()
            
            if progress.is_cancelled():
                self.statusBar().showMessage("Similarity search cancelled")
                return
            
            # Show results dialog
            if similarity_groups:
                dialog = SimilarityDialog(similarity_groups, self)
                dialog.images_deleted.connect(self._on_images_deleted)
                dialog.exec()
            else:
                QMessageBox.information(
                    self,
                    "No Similar Photos",
                    f"No similar photos found with threshold {threshold:.0%}.\n\n"
                    "Try lowering the similarity threshold in AI Tools > Settings."
                )
        
        except Exception as e:
            progress.close()
            QMessageBox.critical(
                self,
                "Error",
                f"Failed to find similar photos:\n{str(e)}"
            )
    
    def _predict_locations(self):
        """Predict GPS locations for images without coordinates"""
        if not self.images:
            QMessageBox.information(
                self,
                "No Images",
                "No images loaded. Please load a directory with images first."
            )
            return
        
        # Find images without GPS coordinates
        images_without_gps = [
            img for img in self.images 
            if img.gps_latitude is None or img.gps_longitude is None
        ]
        
        if not images_without_gps:
            QMessageBox.information(
                self,
                "All Images Have GPS",
                "All loaded images already have GPS coordinates."
            )
            return
        
        # Show progress dialog
        progress = ProgressDialog("Predicting Locations", self)
        progress.set_status("Initializing AI model...")
        progress.set_indeterminate(True)
        progress.show()
        
        # Process events to show the dialog
        from PySide6.QtCore import QCoreApplication
        QCoreApplication.processEvents()
        
        try:
            # Set determinate progress
            progress.set_indeterminate(False)
            
            # Predict locations for each image
            predictions = {}
            for i, image in enumerate(images_without_gps):
                if progress.is_cancelled():
                    break
                
                progress.set_progress(i, len(images_without_gps))
                progress.set_detail(f"Analyzing {image.filepath.name}...")
                QCoreApplication.processEvents()
                
                location_list = self.ai_service.predict_location(image.filepath, top_k=5)
                if location_list:
                    predictions[image.filepath] = location_list
            
            # Close progress dialog
            progress.close()
            
            if progress.is_cancelled():
                self.statusBar().showMessage("Location prediction cancelled")
                return
            
            # Show results dialog
            if predictions:
                dialog = GeolocationDialog(predictions, self)
                dialog.locations_applied.connect(self._on_locations_applied)
                dialog.exec()
            else:
                QMessageBox.warning(
                    self,
                    "No Predictions",
                    "Could not predict locations for any images.\n\n"
                    "This may happen if the images are too abstract or don't contain "
                    "recognizable geographic features."
                )
        
        except Exception as e:
            progress.close()
            QMessageBox.critical(
                self,
                "Error",
                f"Failed to predict locations:\n{str(e)}"
            )
    
    def _show_ai_settings(self):
        """Show AI settings dialog"""
        dialog = SettingsDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            # Reload AI service with new settings
            ai_settings = Config.get_ai_settings()
            self.ai_service = AIService(ai_settings['model_cache_dir'])
            # Apply the Content Credentials badge preference immediately
            self._close_c2pa_popup()
            self._scale_and_display_image()
            self.statusBar().showMessage("Settings updated")
    
    def _on_images_deleted(self, deleted_paths):
        """Handle images deleted from similarity dialog"""
        # Remove deleted images from the list
        self.images = [img for img in self.images if img.filepath not in deleted_paths]
        
        # Refresh the table
        self.populate_table()
        
        # Update map
        self.update_all_images_on_map()
        
        self.statusBar().showMessage(f"Deleted {len(deleted_paths)} image(s)")
    
    def _on_locations_applied(self, locations_dict):
        """Handle locations applied from geolocation dialog
        
        Args:
            locations_dict: Dict of {image_path: {'lat': lat, 'lon': lon, 'country': country, 'city': city}}
        """
        count = 0
        for image_path_str, location_data in locations_dict.items():
            image_path = Path(image_path_str)
            lat = location_data['lat']
            lon = location_data['lon']
            country_name = location_data.get('country')
            city_name = location_data.get('city')
            
            # Find the image in our list
            for image in self.images:
                if image.filepath == image_path:
                    # Prepare GPS metadata with absolute values and explicit Ref tags
                    metadata = {
                        'GPSLatitude': str(abs(lat)),
                        'GPSLatitudeRef': 'N' if lat >= 0 else 'S',
                        'GPSLongitude': str(abs(lon)),
                        'GPSLongitudeRef': 'E' if lon >= 0 else 'W',
                    }
                    
                    # Add country info if available
                    if country_name:
                        # Use country code from reverse geocoding if available (more reliable)
                        country_code = location_data.get('country_code')
                        
                        if not country_code:
                            # Fallback: try to match by country name
                            from .table_delegates import CountryDelegate
                            normalized_country = self.reverse_geocoding_service.normalize_country_name(country_name)
                            for code, name in CountryDelegate.COUNTRY_LIST:
                                if name.lower() == normalized_country.lower():
                                    country_code = code
                                    break
                        
                        # If we found a matching country code, use centralized update logic
                        if country_code:
                            country_metadata = self.update_image_field(image, 'country_code', country_code)
                            # Merge country metadata into main metadata dict
                            metadata.update({k: v for k, v in country_metadata.items() if not k.startswith('_')})
                        else:
                            # Debug: country couldn't be matched
                            print(f"Warning: Could not find country code for '{country_name}'")
                    
                    # Add city if available
                    if city_name:
                        metadata['IPTC:City'] = city_name
                        metadata['XMP-photoshop:City'] = city_name
                        image.city = city_name
                    
                    # Write GPS coordinates and location metadata
                    self.exiftool_service.write_metadata([image.filepath], metadata)
                    
                    # Update image model GPS coordinates
                    image.gps_latitude = lat
                    image.gps_longitude = lon
                    count += 1
                    break
        
        # Refresh the table
        self.populate_table()
        
        # Update map
        self.update_all_images_on_map()
        
        self.statusBar().showMessage(f"Applied GPS coordinates and location info to {count} image(s)")


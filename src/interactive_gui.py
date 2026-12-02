"""
Simple GUI for interactive bot tester with image and audio support.
"""

import tkinter as tk
from tkinter import scrolledtext, messagebox, filedialog
from tkinter import ttk
import os
import sys
import traceback
from pathlib import Path
from threading import Thread
from io import BytesIO, StringIO
import urllib.request
import urllib.error
import subprocess
import time
import re

sys.path.insert(0, str(Path(__file__).parent))
from interactive_test import InteractiveTester

try:
    from PIL import Image, ImageTk, ImageDraw, ImageSequence
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

if sys.stdout:
    print("[STARTUP] interactive_gui.py starting...")

class TerminalCapture:
    """Captures stdout/stderr and redirects to both console and GUI."""
    def __init__(self, original_stdout, get_active_tab=None, refresh_terminal_callback=None):
        self.terminal_widget = None  # Set later after GUI is initialized
        self.original_stdout = original_stdout
        self.buffer = []
        self.get_active_tab = get_active_tab
        self.refresh_terminal_callback = refresh_terminal_callback
    
    def set_terminal_widget(self, widget):
        """Set the terminal widget after GUI is initialized."""
        self.terminal_widget = widget
    
    def write(self, message):
        """Write message to both console and GUI terminal."""
        if not message:
            return
        
        # Try to write to original stdout
        try:
            if self.original_stdout and hasattr(self.original_stdout, 'write'):
                self.original_stdout.write(message)
                if hasattr(self.original_stdout, 'flush'):
                    self.original_stdout.flush()
        except:
            pass

        # Store terminal text on the active tab so each tab keeps isolated history.
        try:
            if callable(self.get_active_tab):
                active_tab = self.get_active_tab()
                if active_tab is not None and hasattr(active_tab, 'terminal_buffer'):
                    active_tab.terminal_buffer.append(message)
        except Exception:
            pass
        
        # Add to GUI terminal if initialized
        if self.terminal_widget and message.strip():
            try:
                if callable(self.refresh_terminal_callback):
                    self.refresh_terminal_callback()
                else:
                    self.terminal_widget.config(state=tk.NORMAL)
                    self.terminal_widget.insert(tk.END, message)
                    self.terminal_widget.see(tk.END)
                    self.terminal_widget.config(state=tk.DISABLED)
            except:
                pass
    
    def flush(self):
        """Flush the stream."""
        try:
            if self.original_stdout and hasattr(self.original_stdout, 'flush'):
                self.original_stdout.flush()
        except:
            pass
    
    def isatty(self):
        """Return whether this is a tty."""
        return False


class BotTestTab:
    """Represents a single bot test tab with its own tester and UI."""
    def __init__(self, notebook, parent_gui, tab_number=1):
        self.parent_gui = parent_gui
        self.tester = None  # Will be InteractiveTester instance when bot is loaded
        self.bot_path = None
        self.bot_display_name = "ClankBot"
        self.terminal_buffer = []  # Per-tab terminal history
        self.photo_images = []  # Store image references to prevent garbage collection
        self._profile_labels = []
        self._profile_frames = []
        self._profile_delays = []
        self._profile_path = None
        self._profile_job = None
        self._profile_index = 0
        self.tab_number = tab_number
        
        # Tab-specific terminal widget
        self.terminal_widget = None  # Will be created by parent GUI
        
        # Test settings for this tab
        self.current_user_role = "admin"  # admin or user
        self.current_error_code = None  # 409, 404, 503, etc
        self.attached_image_path = None  # Path to attached image/patch file
        self.current_viewer_mode = "admin"  # admin, user, system, custom
        self.current_viewer_user_id = "admin_test_123"
        self.loading_indicator_active = False
        self.loading_indicator_message = ""
        self.loading_indicator_frame = 0
        
        # Create tab frame (for notebook)
        self.frame = ttk.Frame(notebook)
        notebook.add(self.frame, text=f"Tab {tab_number} ✕")
        self.tab_index = notebook.index(self.frame)
        self.notebook = notebook
        
        # Chat display using Canvas for bubbles (will be embedded in parent's chat_container)
        self.chat_canvas = tk.Canvas(
            self.frame,
            bg="#ffffff",
            highlightthickness=0
        )
        
        # Create scrollable frame inside canvas
        self.chat_frame = tk.Frame(self.chat_canvas, bg="#ffffff")
        self.chat_window = self.chat_canvas.create_window(0, 0, window=self.chat_frame, anchor="nw")
        
        # Add scrollbar
        scrollbar = tk.Scrollbar(self.frame, command=self.chat_canvas.yview)
        self.chat_canvas.config(yscrollcommand=scrollbar.set)
        
        self.chat_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=5, pady=5)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 5), pady=5)
        
        # Bind canvas resize to update scrollregion
        self.chat_canvas.bind("<Configure>", self._on_canvas_configure)
        self.chat_frame.bind("<Configure>", self._on_frame_configure)
    
    def _on_canvas_configure(self, event):
        """Update canvas scroll region when configured."""
        self.chat_canvas.itemconfig(self.chat_window, width=event.width)
    
    def _on_frame_configure(self, event):
        """Update scroll region when frame changes size."""
        self.chat_canvas.configure(scrollregion=self.chat_canvas.bbox("all"))
    
    def _create_rounded_bubble_image(self, text, bg_color, text_color, is_system=False):
        """Create a PIL image with rounded corners for a message bubble."""
        if not HAS_PIL:
            return None
        
        # Parameters
        padding = 12
        max_width = 350 if not is_system else 300
        border_radius = 15

        # Build wrapped lines based on measured pixel width to prevent clipping.
        max_text_width = max_width - (padding * 2)
        measurer = ImageDraw.Draw(Image.new('RGB', (1, 1), '#ffffff'))

        def _text_width(value):
            if not value:
                return 0
            left, top, right, bottom = measurer.textbbox((0, 0), value)
            return right - left

        def _wrap_line(raw_line):
            if raw_line == "":
                return [""]

            wrapped = []
            words = raw_line.split(" ")
            current = ""

            for word in words:
                candidate = word if not current else f"{current} {word}"
                if _text_width(candidate) <= max_text_width:
                    current = candidate
                    continue

                if current:
                    wrapped.append(current)
                    current = ""

                if _text_width(word) <= max_text_width:
                    current = word
                    continue

                # Hard-wrap very long unbroken words
                chunk = ""
                for char in word:
                    trial = f"{chunk}{char}"
                    if _text_width(trial) <= max_text_width or not chunk:
                        chunk = trial
                    else:
                        wrapped.append(chunk)
                        chunk = char
                current = chunk

            if current:
                wrapped.append(current)

            return wrapped or [""]

        lines = []
        for raw in text.split('\n'):
            lines.extend(_wrap_line(raw))

        if not lines:
            lines = [""]

        left, top, right, bottom = measurer.textbbox((0, 0), "Ag")
        line_height = max(14, (bottom - top) + 3)
        max_line_width = max(_text_width(line) for line in lines)
        bubble_width = min(max_line_width + (padding * 2), max_width)
        bubble_height = (len(lines) * line_height) + (padding * 2)
        
        # Create image with white background
        img = Image.new('RGB', (bubble_width, bubble_height), '#ffffff')
        draw = ImageDraw.Draw(img, 'RGBA')
        
        # Draw rounded rectangle
        draw.rounded_rectangle(
            [(0, 0), (bubble_width - 1, bubble_height - 1)],
            radius=border_radius,
            fill=bg_color,
            outline=None
        )
        
        # Draw text
        y_pos = padding
        for line in lines:
            draw.text((padding, y_pos), line, fill=text_color, font=None)
            y_pos += line_height
        
        return ImageTk.PhotoImage(img)
    
    def _create_message_bubble(self, text, is_bot=True, pfp_widget=None, user_role=None, mention_hit=False):
        """Create a styled message bubble widget."""
        # Check if this is a system message
        is_system = text.strip().startswith('[') and any(tag in text for tag in ['[INFO]', '[SUCCESS]', '[ERROR]', '[BOT]'])
        
        if is_system:
            # System message - centered, muted style
            bubble_frame = tk.Frame(self.chat_frame, bg="#ffffff")
            bubble_frame.pack(fill=tk.X, padx=10, pady=3)
            
            # Determine color based on type
            if '[SUCCESS]' in text:
                bg_color = (212, 237, 218)  # Light green
                text_color = (21, 87, 36)  # Dark green
            elif '[ERROR]' in text:
                bg_color = (248, 215, 218)  # Light red
                text_color = (114, 28, 36)  # Dark red
            elif '[BOT]' in text:
                bg_color = (255, 243, 205)  # Light yellow
                text_color = (133, 100, 4)  # Dark yellow
            else:
                bg_color = (226, 227, 229)  # Light gray
                text_color = (56, 61, 65)  # Dark gray
            
            # Create rounded bubble
            if HAS_PIL:
                photo = self._create_rounded_bubble_image(text, bg_color, text_color, is_system=True)
                if photo:
                    self.photo_images.append(photo)
                    label = tk.Label(bubble_frame, image=photo, bg="#ffffff", bd=0)
                    label.pack()
            else:
                # Fallback without PIL
                text_bubble = tk.Frame(bubble_frame, bg=self._color_to_hex(bg_color), relief=tk.FLAT, bd=0)
                text_bubble.pack(fill=tk.X, padx=(80, 80))
                
                label = tk.Label(
                    text_bubble,
                    text=text,
                    font=("Arial", 8),
                    bg=self._color_to_hex(bg_color),
                    fg=self._color_to_hex(text_color),
                    wraplength=400,
                    justify=tk.CENTER,
                    padx=8,
                    pady=4
                )
                label.pack(fill=tk.BOTH, expand=True)
        else:
            # Regular message - left or right aligned
            bubble_frame = tk.Frame(self.chat_frame, bg="#ffffff")
            bubble_frame.pack(fill=tk.X, padx=10, pady=5)

            # Mention notification banner for bot messages that mention the active viewer
            if mention_hit and is_bot:
                mention_label = tk.Label(
                    bubble_frame,
                    text="YOU WERE MENTIONED",
                    font=("Arial", 8, "bold"),
                    bg="#fff3cd",
                    fg="#7a5600",
                    padx=8,
                    pady=2
                )
                mention_label.pack(anchor=tk.W, padx=(50, 0), pady=(0, 3))
            
            # Display user name/role above message if not bot
            if not is_bot and user_role:
                name_frame = tk.Frame(bubble_frame, bg="#ffffff")
                name_frame.pack(fill=tk.X, padx=(50, 0), pady=(0, 2))
                
                # Capitalize and format the user role
                role_display = user_role.title() if user_role else "User"
                name_label = tk.Label(name_frame, text=f"{role_display}:", font=("Arial", 9, "bold"), bg="#ffffff", fg="#0078ff")
                name_label.pack(side=tk.RIGHT)
            
            # Inner bubble with colored background
            if is_bot:
                # Tint bot bubble when the active viewer is mentioned.
                bubble_bg = (255, 243, 205) if mention_hit else (232, 232, 232)
                text_color = (0, 0, 0)  # Black
            else:
                bubble_bg = (0, 122, 255)  # Blue for user
                text_color = (255, 255, 255)  # White
            
            # Create rounded bubble with PIL
            if HAS_PIL:
                photo = self._create_rounded_bubble_image(text, bubble_bg, text_color, is_system=False)
                if photo:
                    self.photo_images.append(photo)
                    
                    # If there's a PFP, add it first (bot only)
                    if pfp_widget and is_bot:
                        content_frame = tk.Frame(bubble_frame, bg="#ffffff")
                        content_frame.pack(fill=tk.X)
                        
                        pfp_frame = tk.Frame(content_frame, bg="#ffffff")
                        pfp_frame.pack(side=tk.LEFT, padx=(0, 8), pady=5)
                        pfp_widget.pack(in_=pfp_frame)
                        
                        img_label = tk.Label(content_frame, image=photo, bg="#ffffff", bd=0)
                        img_label.pack(side=tk.LEFT)
                    else:
                        # Right-align for user messages
                        if not is_bot:
                            align_frame = tk.Frame(bubble_frame, bg="#ffffff")
                            align_frame.pack(fill=tk.X)
                            img_label = tk.Label(align_frame, image=photo, bg="#ffffff", bd=0)
                            img_label.pack(side=tk.RIGHT, padx=(50, 0))
                        else:
                            img_label = tk.Label(bubble_frame, image=photo, bg="#ffffff", bd=0)
                            img_label.pack()
            else:
                # Fallback without PIL - old style frames
                if pfp_widget and is_bot:
                    content_frame = tk.Frame(bubble_frame, bg="#ffffff")
                    content_frame.pack(fill=tk.X)
                    
                    pfp_frame = tk.Frame(content_frame, bg="#ffffff")
                    pfp_frame.pack(side=tk.LEFT, padx=(0, 8), pady=5)
                    pfp_widget.pack(in_=pfp_frame)
                    
                    text_bubble = tk.Frame(content_frame, bg=self._color_to_hex(bubble_bg), relief=tk.FLAT, bd=0)
                    text_bubble.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
                else:
                    if not is_bot:
                        align_frame = tk.Frame(bubble_frame, bg="#ffffff")
                        align_frame.pack(fill=tk.X)
                        
                        text_bubble = tk.Frame(align_frame, bg=self._color_to_hex(bubble_bg), relief=tk.FLAT, bd=0)
                        text_bubble.pack(side=tk.RIGHT, padx=(50, 0))
                    else:
                        text_bubble = tk.Frame(bubble_frame, bg=self._color_to_hex(bubble_bg), relief=tk.FLAT, bd=0)
                        text_bubble.pack(fill=tk.X)
                
                label = tk.Label(
                    text_bubble,
                    text=text,
                    font=("Arial", 9),
                    bg=self._color_to_hex(bubble_bg),
                    fg=self._color_to_hex(text_color),
                    wraplength=400,
                    justify=tk.LEFT,
                    padx=12,
                    pady=8
                )
                label.pack(fill=tk.BOTH, expand=True)
        
        return bubble_frame
    
    def _color_to_hex(self, rgb_tuple):
        """Convert RGB tuple to hex color."""
        return '#{:02x}{:02x}{:02x}'.format(rgb_tuple[0], rgb_tuple[1], rgb_tuple[2])

    def _stop_profile_animation(self):
        if self._profile_job is not None:
            self.parent_gui.root.after_cancel(self._profile_job)
            self._profile_job = None

    def _show_profile_frame(self):
        self._profile_labels = [label for label in self._profile_labels if label.winfo_exists()]
        for label in self._profile_labels:
            label.configure(image=self._profile_frames[self._profile_index])

    def _advance_profile_frame(self):
        self._profile_job = None
        if not self._profile_frames:
            return
        self._profile_index = (self._profile_index + 1) % len(self._profile_frames)
        self._show_profile_frame()
        if self._profile_labels:
            self._profile_job = self.parent_gui.root.after(
                self._profile_delays[self._profile_index], self._advance_profile_frame,
            )

    def _set_profile_image(self, image_path):
        if image_path != self._profile_path:
            frames = []
            delays = []
            with Image.open(image_path) as image:
                for source in ImageSequence.Iterator(image):
                    frame = source.convert("RGBA")
                    frame.thumbnail((28, 28), Image.Resampling.LANCZOS)
                    bordered = Image.new("RGB", (32, 32), (180, 180, 180))
                    bordered.paste(Image.new("RGB", (28, 28), "white"), (2, 2))
                    bordered.paste(frame, (2, 2), frame)
                    frames.append(ImageTk.PhotoImage(bordered))
                    delays.append(max(10, int(source.info.get("duration") or 100)))
            self._stop_profile_animation()
            self._profile_frames = frames
            self._profile_delays = delays
            self._profile_path = image_path
            self._profile_index = 0
        self._show_profile_frame()
        if self._profile_job is None and len(self._profile_frames) > 1 and self._profile_labels:
            self._profile_job = self.parent_gui.root.after(
                self._profile_delays[self._profile_index], self._advance_profile_frame,
            )

    def display_bot_profile(self, image_path, add_header=True):
        """Update all avatar headers on the Tk thread, optionally adding a new one."""
        if not self.chat_frame.winfo_exists():
            return
        if not HAS_PIL:
            self.display_message(f"{self.bot_display_name}: [profile: {image_path}]", is_bot=True)
            return
        if add_header:
            bubble = tk.Frame(self.chat_frame, bg="#ffffff")
            bubble.pack(fill=tk.X, padx=10, pady=5)
            tk.Label(bubble, text="=" * 25, font=("Arial", 8), bg="#ffffff", fg="#888").pack()
            content = tk.Frame(bubble, bg="#ffffff")
            content.pack(fill=tk.X)
            label = tk.Label(content, bg="#ffffff", bd=0)
            label.pack(side=tk.LEFT, padx=(0, 8), pady=5)
            self._profile_labels.append(label)
            tk.Label(
                content, text=f"{self.bot_display_name}:", font=("Arial", 10, "bold"), bg="#ffffff",
            ).pack(side=tk.LEFT, pady=5)
        try:
            self._set_profile_image(image_path)
        except (OSError, ValueError, tk.TclError) as exc:
            print(f"[GUI ERROR] Could not display bot profile: {exc}")
            self.display_message(f"[BOT PROFILE ERROR] {exc}", is_bot=True)
    
    def clear_display(self):
        """Clear the chat display."""
        self._stop_profile_animation()
        self._profile_labels = []
        self._profile_frames = []
        self._profile_delays = []
        self._profile_path = None
        self._profile_index = 0
        for widget in self.chat_frame.winfo_children():
            widget.destroy()
        self.photo_images = []  # Clear cached images
    
    def update_tab_title(self):
        """Update tab title based on loaded bot."""
        if self.bot_path:
            title = Path(self.bot_path).name
        else:
            title = f"Tab {self.tab_number}"
        self.notebook.tab(self.tab_index, text=f"{title} ✕")
    
    def display_message(self, text, is_bot=True, user_role=None, mention_hit=False):
        """Add text to chat display as a styled bubble. Thread-safe via root.after()."""
        try:
            if not hasattr(self, 'chat_frame') or not self.chat_frame:
                print(f"[DEBUG] chat_frame not available")
                return
            
            # Clean text
            text = text.strip()
            if not text:
                return
            
            # Schedule GUI update on main thread
            def update_gui():
                try:
                    # Create bubble on main thread
                    self._create_message_bubble(text, is_bot=is_bot, user_role=user_role, mention_hit=mention_hit)
                    
                    # Scroll to bottom after layout settles.
                    self.chat_frame.update_idletasks()
                    self.chat_canvas.configure(scrollregion=self.chat_canvas.bbox("all"))
                    self.chat_canvas.after_idle(lambda: self.chat_canvas.yview_moveto(1.0))
                except Exception as e:
                    print(f"[DEBUG] Error in GUI update: {e}")
            
            # Use root.after() to schedule on main thread (thread-safe)
            self.parent_gui.root.after(0, update_gui)
        except Exception as e:
            print(f"[DEBUG] display_message error: {e}")


class SimpleBotTesterGUI:
    TEST_USER_IDS = {
        "admin": "admin_test_123",
        "user": "user_test_456",
        "system": "system"
    }

    def __init__(self, root, initial_bot_path=None):
        self.root = root
        self.root.title("Interactive Bot Tester")
        self.root.geometry("900x800")
        
        # Set window icon if available
        try:
            # For PyInstaller bundled app, check bundled location first
            icon_loaded = False
            if hasattr(sys, '_MEIPASS'):
                icon_path = os.path.join(sys._MEIPASS, 'icon.ico')
                if os.path.exists(icon_path):
                    self.root.iconbitmap(icon_path)
                    print(f"[GUI INIT] Loaded bundled icon from: {icon_path}")
                    icon_loaded = True
            
            # Try other locations for development
            if not icon_loaded:
                icon_paths = [
                    'icon.ico',  # Current directory
                    os.path.join(os.path.dirname(__file__), '..', 'icon.ico'),  # Parent directory
                    os.path.join(os.getcwd(), 'icon.ico'),  # Working directory
                    os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'icon.ico')),  # Absolute path
                ]
                
                for icon_path in icon_paths:
                    if os.path.exists(icon_path):
                        self.root.iconbitmap(icon_path)
                        print(f"[GUI INIT] Loaded icon from: {icon_path}")
                        icon_loaded = True
                        break
            
            if not icon_loaded:
                print(f"[GUI INIT] Icon not found")
        except Exception as e:
            print(f"[GUI INIT] Could not load icon: {e}")
        
        self.current_tab = None
        self.tabs = []  # List of BotTestTab objects
        self.terminal_widget = None  # Will be set in setup_ui
        self.original_stdout = sys.stdout
        self._spinner_frames = ["|", "/", "-", "\\"]
        self._loading_spinner_job = None
        
        print("[GUI INIT] Starting UI setup...")
        try:
            self.setup_ui()
        except Exception as e:
            print(f"[GUI ERROR] setup_ui failed: {e}")
            import traceback
            traceback.print_exc()
            return
        
        # NOW set up stdout/stderr capture (AFTER setup_ui completes)
        self.terminal_capture = TerminalCapture(
            self.original_stdout,
            get_active_tab=lambda: self.current_tab,
            refresh_terminal_callback=self._refresh_terminal_for_current_tab,
        )
        sys.stdout = self.terminal_capture
        sys.stderr = self.terminal_capture
        
        # Tell the capture where to send output
        self.terminal_capture.set_terminal_widget(self.terminal_widget)
        
        print("[GUI INIT] UI setup complete - GUI is ready")
        
        # Load initial bot if provided via command-line argument
        if initial_bot_path and os.path.isdir(initial_bot_path):
            self.root.after(100, lambda: self.load_bot_from_path(initial_bot_path))

    def _resolve_bot_dir(self, bot_path):
        """Resolve bot directory from either a folder path or app.py-like file path."""
        if not bot_path:
            return None
        if os.path.isdir(bot_path):
            return bot_path
        return os.path.dirname(bot_path)

    def _parse_simple_yaml_map(self, yaml_path):
        """Parse simple key:value YAML pairs without requiring extra dependencies."""
        values = {}
        if not yaml_path or not os.path.exists(yaml_path):
            return values
        try:
            with open(yaml_path, "r", encoding="utf-8") as f:
                for raw_line in f:
                    line = raw_line.split("#", 1)[0].strip()
                    if not line or ":" not in line:
                        continue
                    key, value = line.split(":", 1)
                    values[key.strip()] = value.strip().strip("\"'")
        except Exception as exc:
            print(f"[GUI WARN] Could not parse {yaml_path}: {exc}")
        return values

    def _read_bot_display_name(self, bot_path):
        """Read bot display name from botinfo.yaml (botname/name), with fallback."""
        bot_dir = self._resolve_bot_dir(bot_path)
        if not bot_dir:
            return "ClankBot"
        info = self._parse_simple_yaml_map(os.path.join(bot_dir, "botinfo.yaml"))
        candidate = info.get("botname") or info.get("name")
        if candidate:
            return str(candidate).strip()
        return Path(bot_dir).name or "ClankBot"
    
    def setup_ui(self):
        """Create the GUI layout with tabs."""
        try:
            # Top frame - controls
            top_frame = tk.Frame(self.root, bg="#f0f0f0")
            top_frame.pack(fill=tk.X, side=tk.TOP, padx=10, pady=10)
            
            tk.Label(top_frame, text="Bot Tester", font=("Arial", 14, "bold"), bg="#f0f0f0").pack(side=tk.LEFT, padx=10, pady=10)
            tk.Button(top_frame, text="Load Bot", command=self.load_bot, width=12, relief=tk.RAISED, bg="#4CAF50", fg="white").pack(side=tk.LEFT, padx=5)
            tk.Button(top_frame, text="Reset State", command=self.reset_state, width=12, relief=tk.RAISED, bg="#FFC107", fg="black").pack(side=tk.LEFT, padx=5)
            
            self.status_label = tk.Label(top_frame, text="No bot loaded", font=("Arial", 10), bg="#f0f0f0", fg="#666")
            self.status_label.pack(side=tk.LEFT, padx=20)
            
            # Main content area
            content_frame = tk.Frame(self.root, bg="white")
            content_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
            
            # ===== TOP: CONTROLS PANEL =====
            controls_frame = tk.Frame(content_frame, bg="white")
            controls_frame.pack(fill=tk.X, pady=(0, 10))
            
            tk.Label(controls_frame, text="User Role:", font=("Arial", 9), bg="white").pack(side=tk.LEFT, padx=(0, 5))
            self.role_var = tk.StringVar(value="admin")
            tk.OptionMenu(controls_frame, self.role_var, "admin", "user", "system", command=self._on_role_changed).pack(side=tk.LEFT, padx=(0, 20))
            
            tk.Label(controls_frame, text="Error Scenario:", font=("Arial", 9), bg="white").pack(side=tk.LEFT, padx=(0, 5))
            self.error_var = tk.StringVar(value="None")
            tk.OptionMenu(controls_frame, self.error_var, "None", "409 Conflict", "404 Not Found", "503 Unavailable", "429 Rate Limited", command=self._on_error_changed).pack(side=tk.LEFT)

            tk.Label(controls_frame, text="View As:", font=("Arial", 9), bg="white").pack(side=tk.LEFT, padx=(20, 5))
            self.viewer_var = tk.StringVar(value="admin")
            tk.OptionMenu(controls_frame, self.viewer_var, "admin", "user", "system", "custom", command=self._on_viewer_changed).pack(side=tk.LEFT, padx=(0, 5))

            self.viewer_user_id_var = tk.StringVar(value=self.TEST_USER_IDS["admin"])
            self.viewer_user_id_entry = tk.Entry(controls_frame, textvariable=self.viewer_user_id_var, width=18, font=("Arial", 9), relief=tk.SUNKEN, bd=1)
            self.viewer_user_id_entry.pack(side=tk.LEFT)
            self.viewer_user_id_entry.bind("<KeyRelease>", self._on_viewer_user_id_changed)
            
            # ===== MAIN CONTENT: Resizable paned window with Chat (LEFT) and Terminal (RIGHT) =====
            main_frame = tk.PanedWindow(content_frame, orient=tk.HORIZONTAL, bg="white", sashwidth=5)
            main_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 10))
            
            # LEFT SIDE: Notebook with tabs and chat content
            left_container = tk.Frame(main_frame, bg="white")
            main_frame.add(left_container, width=500)  # Initial width for left pane
            
            # Tabs bar and content
            self.notebook = ttk.Notebook(left_container)
            self.notebook.pack(fill=tk.BOTH, expand=True)
            self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)
            
            # + New Tab button
            plus_button = tk.Button(left_container, text="+ ", command=self.new_tab, relief=tk.FLAT, bg="#2196F3", fg="white", font=("Arial", 12, "bold"), width=3)
            plus_button.pack(anchor=tk.NE, padx=5, pady=2)
            
            # Create first tab
            self.new_tab()
            
            # RIGHT SIDE: Terminal Area (fixed width pane)
            terminal_container = tk.Frame(main_frame, bg="white")
            main_frame.add(terminal_container, width=500)  # Initial width for right pane
            
            # Terminal label
            term_label = tk.Label(terminal_container, text="Terminal", font=("Arial", 10, "bold"), bg="white", fg="#333")
            term_label.pack(anchor=tk.W, padx=5, pady=(5, 2))
            
            # Terminal display
            self.terminal_widget = tk.Text(
                terminal_container,
                font=("Courier", 8),
                bg="#1e1e1e",
                fg="#00ff00",
                wrap=tk.WORD,
                relief=tk.SUNKEN,
                bd=1
            )
            
            # Terminal scrollbar
            term_scrollbar = tk.Scrollbar(terminal_container, command=self.terminal_widget.yview)
            self.terminal_widget.config(yscrollcommand=term_scrollbar.set)
            
            self.terminal_widget.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 2), pady=2)
            term_scrollbar.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 5), pady=2)
            
            self.terminal_widget.config(state=tk.DISABLED)
            
            # ===== BOTTOM: MESSAGE INPUT =====
            input_label = tk.Label(content_frame, text="Send Message:", font=("Arial", 11, "bold"), bg="white", fg="#333")
            input_label.pack(anchor=tk.W, padx=10)
            
            input_frame = tk.Frame(content_frame, bg="white")
            input_frame.pack(fill=tk.X, pady=(5, 10), padx=10)
            
            self.input_field = tk.Entry(input_frame, font=("Arial", 10), relief=tk.SUNKEN, bd=1)
            self.input_field.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 5))
            self.input_field.bind("<Return>", lambda e: self.send_message())
            
            tk.Button(input_frame, text="Send", command=self.send_message, width=10, relief=tk.RAISED, bg="#2196F3", fg="white").pack(side=tk.LEFT)
            tk.Button(input_frame, text="📎 Attach", command=self.attach_image, width=10, relief=tk.RAISED, bg="#FF9800", fg="white").pack(side=tk.LEFT, padx=2)
            
            # Attachment status label
            self.attachment_label = tk.Label(content_frame, text="", font=("Arial", 9), bg="white", fg="#666")
            self.attachment_label.pack(anchor=tk.W, padx=10)

            # Keyboard shortcuts
            self.root.bind("<Control-w>", lambda e: self.close_current_tab())  # Ctrl+W to close tab
            self.root.bind("<Control-t>", lambda e: self.new_tab())  # Ctrl+T to open new tab

            # Make input field focus
            self.input_field.focus()
            print("[GUI INIT] setup_ui completed successfully")
        except Exception as e:
            print(f"[GUI ERROR] setup_ui failed: {e}")
            import traceback
            traceback.print_exc()
    
    def _on_tab_changed(self, event):
        """Handle tab change event - sync UI to current tab settings."""
        try:
            selected_index = self.notebook.index("current")
            if 0 <= selected_index < len(self.tabs):
                self.current_tab = self.tabs[selected_index]
                bot_name = self.current_tab.bot_display_name if self.current_tab.bot_path else "No bot"
                self.status_label.config(text=f"Bot loaded: {bot_name}")
                self._refresh_terminal_for_current_tab()
                
                # Sync UI controls to current tab's settings
                self.role_var.set(self.current_tab.current_user_role)
                error_code = self.current_tab.current_error_code
                error_display = {None: "None", 409: "409 Conflict", 404: "404 Not Found", 503: "503 Unavailable", 429: "429 Rate Limited"}.get(error_code, "None")
                self.error_var.set(error_display)
                self.viewer_var.set(self.current_tab.current_viewer_mode)
                self.viewer_user_id_var.set(self.current_tab.current_viewer_user_id)
                
                # Sync terminal widget (clear and show tab's content if available)
                if hasattr(self.current_tab, 'terminal_widget') and self.current_tab.terminal_widget:
                    # Update the main terminal_widget to reference this tab's content
                    print(f"[TAB SWITCH] Switched to tab with {len(self.current_tab.chat_frame.winfo_children())} messages")
        except Exception as e:
            print(f"[TAB ERROR] {e}")

    def _refresh_terminal_for_current_tab(self):
        """Render the active tab's terminal history into the shared terminal widget."""
        if not self.terminal_widget:
            return
        try:
            content = ""
            if self.current_tab and hasattr(self.current_tab, 'terminal_buffer'):
                content = "".join(self.current_tab.terminal_buffer)

            self.terminal_widget.config(state=tk.NORMAL)
            self.terminal_widget.delete("1.0", tk.END)
            if content:
                self.terminal_widget.insert(tk.END, content)
            if self.current_tab and self.current_tab.loading_indicator_active:
                frame = self._spinner_frames[self.current_tab.loading_indicator_frame]
                message = self.current_tab.loading_indicator_message or "Loading..."
                self.terminal_widget.insert(tk.END, f"\n[{frame}] {message}")
            self.terminal_widget.see(tk.END)
            self.terminal_widget.config(state=tk.DISABLED)
        except Exception as exc:
            try:
                print(f"[TERMINAL REFRESH ERROR] {exc}")
            except Exception:
                pass

    def _ensure_loading_spinner(self):
        """Start spinner loop if any tab has an active loading indicator."""
        if self._loading_spinner_job is None:
            self._loading_spinner_job = self.root.after(120, self._tick_loading_spinner)

    def _tick_loading_spinner(self):
        """Advance loading spinner frames and refresh active tab terminal."""
        active_tabs = [tab for tab in self.tabs if tab.loading_indicator_active]
        if not active_tabs:
            self._loading_spinner_job = None
            return

        for tab in active_tabs:
            tab.loading_indicator_frame = (tab.loading_indicator_frame + 1) % len(self._spinner_frames)

        if self.current_tab and self.current_tab.loading_indicator_active:
            self._refresh_terminal_for_current_tab()

        self._loading_spinner_job = self.root.after(120, self._tick_loading_spinner)

    def _start_tab_loading_indicator(self, tab, message):
        """Enable animated loading indicator in terminal for the given tab."""
        if not tab:
            return
        tab.loading_indicator_active = True
        tab.loading_indicator_message = message
        tab.loading_indicator_frame = 0
        if self.current_tab is tab:
            self._refresh_terminal_for_current_tab()
        self._ensure_loading_spinner()

    def _stop_tab_loading_indicator(self, tab, final_message=None):
        """Disable animated loading indicator and optionally append a terminal log line."""
        if not tab:
            return
        tab.loading_indicator_active = False
        tab.loading_indicator_message = ""
        tab.loading_indicator_frame = 0
        if final_message:
            tab.terminal_buffer.append(f"[LOAD] {final_message}\n")
        if self.current_tab is tab:
            self._refresh_terminal_for_current_tab()
    
    def _on_notebook_click(self, event):
        """Handle clicks on notebook tabs - detect close button clicks."""
        # Get the tab index at the click location
        try:
            clicked_tab = self.notebook.index(f"@{event.x},{event.y}")
            
            # Check if click is near the end of tab (where ✕ would be)
            # If user clicks on rightmost 20 pixels of tab, assume it's the close button
            tab_text = self.notebook.tab(clicked_tab, "text")
            
            # Middle-click or if text ends with ✕, close the tab
            if event.num == 2 or tab_text.endswith("✕"):  # Middle mouse button or detected close area
                if len(self.tabs) > 1:
                    self._close_tab_by_index(clicked_tab)
        except:
            pass  # Click was not on a tab
    
    def _close_tab_by_index(self, tab_index):
        """Close a tab by index."""
        if len(self.tabs) <= 1:
            messagebox.showwarning("Cannot Close", "You must keep at least one tab open.")
            return
        
        if 0 <= tab_index < len(self.tabs):
            tab = self.tabs[tab_index]
            tab.clear_display()
            self.notebook.forget(tab_index)
            self.tabs.pop(tab_index)
            
            # Renumber remaining tabs
            for i, t in enumerate(self.tabs, 1):
                self.notebook.tab(i-1, text=f"Tab {i} ✕")
                t.tab_number = i
            
            # Select the previous tab or next tab
            if self.tabs:
                new_index = min(tab_index, len(self.tabs) - 1)
                self.current_tab = self.tabs[new_index]
                self.notebook.select(new_index)
    
    def new_tab(self):
        """Create a new bot test tab."""
        tab = BotTestTab(self.notebook, self, tab_number=len(self.tabs) + 1)
        self.tabs.append(tab)
        self.current_tab = tab
        self.notebook.select(len(self.tabs) - 1)
        self._refresh_terminal_for_current_tab()
        
        # Bind click to detect close button
        self.notebook.bind("<Button-1>", self._on_notebook_click)
    
    def _close_tab_by_index(self, tab_index):
        """Close a tab by index."""
        if len(self.tabs) <= 1:
            messagebox.showwarning("Cannot Close", "You must keep at least one tab open.")
            return
        
        if 0 <= tab_index < len(self.tabs):
            tab = self.tabs[tab_index]
            tab.clear_display()
            self.notebook.forget(tab_index)
            self.tabs.pop(tab_index)
            
            # Renumber remaining tabs
            for i, t in enumerate(self.tabs, 1):
                self.notebook.tab(i-1, text=f"Tab {i} ✕")
                t.tab_number = i
            
            # Select the previous tab or next tab
            if self.tabs:
                new_index = min(tab_index, len(self.tabs) - 1)
                self.current_tab = self.tabs[new_index]
                self.notebook.select(new_index)
    
    def _on_role_changed(self, value):
        """Handle user role selection change."""
        if self.current_tab:
            self.current_tab.current_user_role = value
            print(f"[ROLE CHANGED] User role set to: {value}")
    
    def _on_error_changed(self, value):
        """Handle error scenario selection change."""
        if self.current_tab:
            error_map = {"None": None, "409 Conflict": 409, "404 Not Found": 404, "503 Unavailable": 503, "429 Rate Limited": 429}
            self.current_tab.current_error_code = error_map.get(value, None)
            print(f"[ERROR CHANGED] Error scenario set to: {value}")

    def _on_viewer_changed(self, value):
        """Handle mention viewer selection change."""
        if self.current_tab:
            self.current_tab.current_viewer_mode = value
            if value != "custom":
                mapped_user_id = self.TEST_USER_IDS.get(value, "")
                self.current_tab.current_viewer_user_id = mapped_user_id
                self.viewer_user_id_var.set(mapped_user_id)
            print(f"[VIEWER CHANGED] Mention viewer set to: {value} ({self.current_tab.current_viewer_user_id})")

    def _on_viewer_user_id_changed(self, _event=None):
        """Persist custom viewer user id per tab."""
        if self.current_tab:
            self.current_tab.current_viewer_user_id = self.viewer_user_id_var.get().strip()
            if self.current_tab.current_viewer_mode != "custom":
                self.current_tab.current_viewer_mode = "custom"
                self.viewer_var.set("custom")

    def _resolve_viewer_user_id(self):
        """Resolve effective viewer user id for mention matching."""
        if not self.current_tab:
            return ""

        mode = self.current_tab.current_viewer_mode
        if mode == "custom":
            return (self.current_tab.current_viewer_user_id or "").strip()

        return self.TEST_USER_IDS.get(mode, (self.current_tab.current_viewer_user_id or "").strip())

    def _is_viewer_mentioned(self, attachments):
        """Return True if mentions attachment targets the active viewer id."""
        viewer_user_id = self._resolve_viewer_user_id()
        if not viewer_user_id:
            return False

        viewer_user_id = str(viewer_user_id)
        for attachment in attachments or []:
            if attachment.get("type") != "mentions":
                continue
            user_ids = [str(uid) for uid in attachment.get("user_ids", [])]
            if viewer_user_id in user_ids:
                return True
        return False

    def _format_bot_message_text(self, msg_text, attachments):
        """Render mention-anchor text in a user-friendly way for the tester UI."""
        if not msg_text:
            return msg_text

        mention_count = 0
        for attachment in attachments or []:
            if attachment.get("type") == "mentions":
                mention_count = max(mention_count, len(attachment.get("user_ids", [])))

        if mention_count <= 0:
            return msg_text

        stripped = msg_text.strip()

        # GroupMe mention payloads can contain placeholder markers such as "@ @" or "@@@".
        # In the tester, show a friendlier label instead of raw anchors.
        if stripped and re.fullmatch(r"[@\s]+", stripped):
            if mention_count == 1:
                return "mentioning someone..."
            return f"mentioning {mention_count} people..."

        return msg_text
    
    def close_current_tab(self):
        """Close the current tab (keyboard shortcut or button)."""
        if self.current_tab and self.current_tab in self.tabs:
            tab_index = self.tabs.index(self.current_tab)
            self._close_tab_by_index(tab_index)
    
    def load_bot(self):
        """Load a bot from a folder or file."""
        bot_path = filedialog.askdirectory(
            title="Select bot folder",
            initialdir=str(Path(__file__).parent.parent.parent / "bot")
        )
        
        if not bot_path:
            return
        
        self.load_bot_from_path(bot_path)
    
    def _load_bot_thread(self, bot_path, target_tab):
        """Background thread to load bot without freezing GUI."""
        import signal
        import threading

        self.root.after(0, self._start_tab_loading_indicator, target_tab, "Loading bot (installing requirements + initializing addon system)...")
        
        def load_with_timeout():
            try:
                # Display loading message
                if target_tab:
                    target_tab.display_message("[INFO] Loading bot (installing requirements + initializing addon system)...", is_bot=True)
                
                # Load bot in background with a timeout
                print("[LOAD] Starting bot load with 60-second timeout (addon system + dependencies)...")
                tester = InteractiveTester(bot_path)
                print("[LOAD] Bot loaded successfully")
                
                # Update GUI from main thread
                self.root.after(0, self._bot_load_success, target_tab, bot_path, tester)
            except Exception as e:
                print(f"[LOAD] Exception during bot load: {e}")
                self.root.after(0, self._bot_load_failed, target_tab, e)
        
        # Start load in a way that allows timeout
        load_thread = threading.Thread(target=load_with_timeout, daemon=True)
        load_thread.daemon = True
        load_thread.start()
        
        # Wait with a timeout - if load takes too long, notify user
        # Increased to 60 seconds to allow addon system initialization + dependency installation
        load_thread.join(timeout=60)
        
        if load_thread.is_alive():
            print("[LOAD] Bot load timed out after 60 seconds")
            self.root.after(0, self._bot_load_failed, target_tab, RuntimeError(
                "Bot module load timed out after 60 seconds. "
                "The bot may have blocking imports, addon initialization, or network operations at module level. "
                "Check that TESTING_MODE is properly set in the bot's environment."
            ))
    
    def _bot_load_success(self, target_tab, bot_path, tester):
        """Callback when bot loads successfully."""
        if not target_tab:
            return
        self._stop_tab_loading_indicator(target_tab, "Bot load completed")

        target_tab.tester = tester
        target_tab.bot_path = bot_path
        target_tab.bot_display_name = self._read_bot_display_name(bot_path)
        target_tab.update_tab_title()
        if self.current_tab is target_tab:
            self.status_label.config(text=f"Bot loaded: {target_tab.bot_display_name}")
        
        try:
            target_tab.display_message(f"[SUCCESS] Bot loaded from {bot_path}", is_bot=True)
            target_tab.display_message(f"Webhook route: {target_tab.tester.webhook_route}", is_bot=True)
        except:
            print("[DEBUG] Could not display success messages")

        if self.current_tab is target_tab:
            self._refresh_terminal_for_current_tab()
        
        self.input_field.focus()
        target_tab.photo_images = []  # Clear cached images
    
    def _bot_load_failed(self, target_tab, error):
        """Callback when bot load fails."""
        self._stop_tab_loading_indicator(target_tab, "Bot load failed")
        if self.current_tab is target_tab:
            self.status_label.config(text="Failed to load bot")
        try:
            if target_tab:
                target_tab.display_message(f"[ERROR] Failed to load bot: {error}", is_bot=True)
                target_tab.display_message(traceback.format_exc(), is_bot=True)
        except:
            print(f"[ERROR] Failed to load bot: {error}")
            traceback.print_exc()
    
    def load_bot_from_path(self, bot_path):
        """Load a bot from a given path (in background thread)."""
        if not self.current_tab:
            return
        target_tab = self.current_tab

        # Clear the text area when loading a new bot
        target_tab.clear_display()
        
        # Start loading in background thread
        load_thread = Thread(target=self._load_bot_thread, args=(bot_path, target_tab), daemon=True)
        load_thread.start()
    
    def send_message(self):
        """Send message to bot with current role/error settings."""
        if not self.current_tab or not self.current_tab.tester:
            messagebox.showwarning("Bot Not Loaded", "Please load a bot first.")
            return
        target_tab = self.current_tab
        
        text = self.input_field.get().strip()
        if not text:
            return
        
        self.input_field.delete(0, tk.END)
        
        # Get current role and error settings
        user_role = self.current_tab.current_user_role
        error_code = self.current_tab.current_error_code
        
        # Display user message in bubble with user role
        self.current_tab.display_message(f"{text}", is_bot=False, user_role=user_role)
        
        # Show waiting message for games (they take 45+ seconds)
        is_game_cmd = any(cmd in text.lower() for cmd in ['!planegame', '!gungame', 'game', 'hard mode', 'refresh'])
        if is_game_cmd:
            self.current_tab.display_message("[BOT] Loading game... (fetching aircraft from Wikipedia, this takes ~45 seconds)", is_bot=True)
        
        # Show error simulation message
        if error_code:
            self.current_tab.display_message(f"[BOT] Simulating error: {error_code}", is_bot=True)
        
        # Run in thread to prevent GUI freeze
        def test():
            try:
                print(f"[TEST DEBUG] Sending message: {text} (role={user_role}, error={error_code})")
                
                # Handle attachments
                attachments = []
                if target_tab.attached_image_path:
                    image_path = target_tab.attached_image_path
                    # Create attachment dict - use mock URL with file path for testing
                    attachments = [{
                        "type": "image",
                        "url": f"mock://{image_path}",
                        "is_local_file": True
                    }]
                    print(f"[TEST DEBUG] Attached image: {image_path}")
                
                # Use appropriate test method based on settings
                if error_code:
                    error_map = {409: "Conflict", 404: "Not Found", 503: "Service Unavailable", 429: "Too Many Requests"}
                    responses = target_tab.tester.test_message_error(text, error_code=error_code, error_msg=error_map.get(error_code, "Error"))
                elif attachments:
                    responses = target_tab.tester.test_message_with_attachments(text, attachments, user_role=user_role)
                else:
                    responses = target_tab.tester.test_message(text, user_role=user_role)
                
                print(f"[TEST DEBUG] test_message() returned {len(responses)} responses")

                # Keep GUI bot label synced to runtime name changes (e.g. !botname / !resetname).
                live_name = getattr(target_tab.tester, "bot_display_name", "")
                if live_name and live_name != target_tab.bot_display_name:
                    target_tab.bot_display_name = live_name
                    if self.current_tab is target_tab:
                        self.root.after(0, lambda: self.status_label.config(text=f"Bot loaded: {live_name}"))
                
                # Get active skin PFP for display
                bot_pfp = target_tab.tester.get_active_skin_pfp()
                if bot_pfp is not None:
                    self.root.after(0, target_tab.display_bot_profile, bot_pfp, bool(responses))
                
                # Display messages with their attachments from returned responses
                if responses:
                    print(f"[TEST DEBUG] Processing {len(responses)} messages")
                    print(f"[TEST DEBUG] Bot PFP: {bot_pfp}")
                    
                    for i, msg_resp in enumerate(responses, 1):
                        print(f"[TEST DEBUG] Message {i}: type={type(msg_resp)}, keys={list(msg_resp.keys()) if isinstance(msg_resp, dict) else 'N/A'}")
                        if isinstance(msg_resp, dict):
                            msg_text = msg_resp.get('text', '')
                            attachments = msg_resp.get('attachments', [])
                            mention_hit = self._is_viewer_mentioned(attachments)
                            display_text = self._format_bot_message_text(msg_text, attachments)
                            
                            # Display text content in bubble
                            if display_text:
                                print(f"[TEST DEBUG] Displaying text for message {i}")
                                target_tab.display_message(f"{display_text}", is_bot=True, mention_hit=mention_hit)

                            if mention_hit:
                                target_tab.display_message("[INFO] Mention alert: this message includes your user ID.", is_bot=True)
                                self.root.after(0, self.root.bell)
                            
                            # Display image if present (from attachments)
                            if attachments:
                                print(f"[TEST DEBUG] Message {i} has {len(attachments)} attachments")
                                for att_idx, attachment in enumerate(attachments):
                                    att_type = attachment.get('type', 'unknown')
                                    print(f"[TEST DEBUG] Attachment {att_idx}: type={att_type}")
                                    if att_type == 'image' and attachment.get('url'):
                                        is_local = attachment.get('is_local_file', False)
                                        print(f"[TEST DEBUG] Displaying image: url={attachment['url'][:60]}..., is_local={is_local}")
                                        self.display_image(attachment['url'], is_local_file=is_local)
                                    elif att_type == 'audio' and attachment.get('url'):
                                        is_local = attachment.get('is_local_file', False)
                                        duration = attachment.get('duration', 7)
                                        print(f"[TEST DEBUG] Calling display_audio for: {attachment['url'][:60]}...")
                                        self.display_audio(attachment['url'], is_local_file=is_local, duration=duration)
                                    elif att_type == 'mentions':
                                        user_ids = attachment.get('user_ids', [])
                                        viewer_id = self._resolve_viewer_user_id() or "(unset)"
                                        mention_status = "(you were mentioned)" if mention_hit else "(not for your viewer id)"
                                        print(f"[TEST DEBUG] Displaying mentions: {user_ids} / viewer={viewer_id}")
                                        target_tab.display_message(
                                            f"\U0001F4CC Mentions ({len(user_ids)}): {', '.join(str(u) for u in user_ids)} | viewer={viewer_id} {mention_status}",
                                            is_bot=True
                                        )
                            else:
                                print(f"[TEST DEBUG] Message {i} has no attachments")
                        else:
                            # Fallback for non-dict responses
                            target_tab.display_message(f"{msg_resp}", is_bot=True)
                    
                    # Add bottom divider after all messages
                    if bot_pfp is not None:
                        divider_frame = tk.Frame(target_tab.chat_frame, bg="#ffffff")
                        divider_frame.pack(fill=tk.X, padx=10, pady=5)
                        divider_label = tk.Label(divider_frame, text="-" * 25, font=("Arial", 8), bg="#ffffff", fg="#888")
                        divider_label.pack()
                else:
                    print(f"[TEST DEBUG] No responses returned!")
                    target_tab.display_message("(no response)", is_bot=True)
                print(f"[TEST DEBUG] Finished displaying all messages")
                
                # Auto-clear attachment after successful send
                if target_tab.attached_image_path:
                    if self.current_tab is target_tab:
                        self.clear_attachment()
                    else:
                        target_tab.attached_image_path = None
            except Exception as e:
                print(f"[TEST ERROR] {e}")
                import traceback
                traceback.print_exc()
                target_tab.display_message(f"[ERROR] {e}", is_bot=True)
        
        thread = Thread(target=test, daemon=True)
        thread.start()
    
    def attach_image(self):
        """Open file dialog to select an image/patch to attach."""
        if not self.current_tab:
            messagebox.showwarning("No Tab", "Please load a bot first.")
            return
        
        file_path = filedialog.askopenfilename(
            title="Select Image or Patch",
            filetypes=[
                ("Image Files", "*.png *.jpg *.jpeg *.gif"),
                ("Patch Files", "*.patch.png"),
                ("All Files", "*.*")
            ]
        )
        
        if file_path:
            self.current_tab.attached_image_path = file_path
            # Display attachment status
            filename = Path(file_path).name
            self.attachment_label.config(text=f"📎 Attached: {filename}", fg="#FF9800")
            print(f"[ATTACHMENT] Selected: {file_path}")
    
    def clear_attachment(self):
        """Clear the attached image."""
        if self.current_tab:
            self.current_tab.attached_image_path = None
            self.attachment_label.config(text="", fg="#666")
            print("[ATTACHMENT] Cleared")
    
    def display_image(self, image_path, is_local_file=False, show_name=False):
        """Display an image from file path or URL."""
        if not HAS_PIL:
            self.current_tab.display_message(f"[BOT IMAGE]\n{image_path}", is_bot=True)
            self.current_tab.display_message("(Install Pillow for inline image display: pip install Pillow)", is_bot=True)
            return
        
        try:
            print(f"[GUI DEBUG display_image] Starting image load: path={image_path[:60] if image_path else 'NONE'}..., is_local={is_local_file}, show_name={show_name}")
            
            if is_local_file:
                # Load directly from local file
                print(f"[GUI DEBUG display_image] Attempting local file load: {image_path}")
                if not os.path.exists(image_path):
                    print(f"[GUI DEBUG display_image] File not found: {image_path}")
                    self.current_tab.display_message(f"[BOT IMAGE - LOCAL FILE NOT FOUND]\n{image_path}", is_bot=True)
                    return
                image = Image.open(image_path)
                print(f"[GUI DEBUG display_image] Successfully opened local image: {image.size}")
            else:
                # Download image from URL with User-Agent header (required by Wikimedia)
                print(f"[GUI DEBUG display_image] Attempting URL download from: {image_path[:80] if image_path else 'NONE'}...")
                try:
                    req = urllib.request.Request(image_path, headers={'User-Agent': 'Mozilla/5.0'})
                    with urllib.request.urlopen(req, timeout=10) as response:
                        print(f"[GUI DEBUG display_image] Got response status: {response.status}")
                        image_data = response.read()
                        print(f"[GUI DEBUG display_image] Downloaded {len(image_data)} bytes")
                    image = Image.open(BytesIO(image_data))
                    print(f"[GUI DEBUG display_image] Successfully opened URL image: {image.size}")
                except urllib.error.HTTPError as he:
                    print(f"[GUI DEBUG display_image] HTTP Error: {he.code} {he.reason}")
                    self.current_tab.display_message(f"[BOT IMAGE - HTTP ERROR {he.code}]\n{image_path}", is_bot=True)
                    return
                except urllib.error.URLError as ue:
                    print(f"[GUI DEBUG display_image] URL Error: {ue.reason}")
                    self.current_tab.display_message(f"[BOT IMAGE - DOWNLOAD ERROR]\n{image_path}\nError: {ue.reason}", is_bot=True)
                    return
            
            # Determine if this is a PFP (check for common PFP sizes and from addons folder)
            is_pfp = is_local_file and (
                image.size == (1080, 1080) or 
                image.size == (256, 256) or
                '/addons/' in image_path.lower()
            )
            
            # Resize appropriately
            if is_pfp or show_name:
                # PFP: Keep square, just slightly larger than text height (28x28)
                max_size = 28
                image.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
                print(f"[GUI DEBUG display_image] PFP resized to: {image.size}")
            else:
                # Regular image: fit to display width
                max_width = 400
                max_height = 300
                image.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)
                print(f"[GUI DEBUG display_image] Resized to: {image.size}")
            
            # Add border for PFP
            if is_pfp or show_name:
                # Create a new image with border
                border_size = 2
                border_color = (180, 180, 180)  # Medium gray
                
                # Create border image
                border_image = Image.new('RGB', (image.size[0] + border_size * 2, image.size[1] + border_size * 2), border_color)
                
                # Paste image on border
                border_image.paste(image, (border_size, border_size))
                
                image = border_image
            
            # Convert to PhotoImage using ImageTk
            photo = ImageTk.PhotoImage(image)
            print(f"[GUI DEBUG display_image] Created PhotoImage")
            
            # Store reference to prevent garbage collection
            self.current_tab.photo_images.append(photo)
            
            # Create image widget in a frame
            if show_name:
                # Create inline PFP with name in bubble
                img_label = tk.Label(self.current_tab.chat_frame, image=photo, bg="#ffffff", bd=0)
                
                # Add to bubble - need to add top divider and header
                bubble_frame = tk.Frame(self.current_tab.chat_frame, bg="#ffffff")
                bubble_frame.pack(fill=tk.X, padx=10, pady=5)
                
                header_label = tk.Label(bubble_frame, text="=" * 25, font=("Arial", 8), bg="#ffffff", fg="#888")
                header_label.pack(anchor=tk.W)
                
                content_frame = tk.Frame(bubble_frame, bg="#ffffff")
                content_frame.pack(fill=tk.X)
                
                img_label.pack(in_=content_frame, side=tk.LEFT, padx=(0, 8), pady=5)
                name_label = tk.Label(content_frame, text=f"{self.current_tab.bot_display_name}:", font=("Arial", 10, "bold"), bg="#ffffff")
                name_label.pack(side=tk.LEFT, pady=5)
            else:
                # Regular image display - left-aligned for bot
                bubble_frame = tk.Frame(self.current_tab.chat_frame, bg="#ffffff")
                bubble_frame.pack(fill=tk.X, padx=10, pady=5)
                
                img_label = tk.Label(bubble_frame, image=photo, bg="#ffffff", bd=0)
                img_label.pack(anchor=tk.W)
            
            self.current_tab.chat_canvas.yview_moveto(1.0)
            self.root.update()
            print(f"[GUI DEBUG display_image] Image displayed successfully")
        
        except Exception as e:
            print(f"[GUI DEBUG display_image] Error: {e}")
            import traceback
            traceback.print_exc()
            self.current_tab.display_message(f"[BOT IMAGE]\n{image_path}\n[Error loading: {e}]", is_bot=True)
    
    def display_audio(self, audio_path, is_local_file=False, duration=7):
        """Display and open audio file with system player."""
        try:
            print(f"[GUI DEBUG display_audio] Called with: path={audio_path}, is_local={is_local_file}, duration={duration}")
            
            filename = os.path.basename(audio_path)
            self.current_tab.display_message(f"[🔊 Audio: {filename} ({duration}s)]", is_bot=True)
            
            # Check if file exists
            if is_local_file:
                if not os.path.exists(audio_path):
                    print(f"[GUI DEBUG display_audio] File not found: {audio_path}")
                    self.current_tab.display_message(f"[ERROR] Local audio file not found: {audio_path}", is_bot=True)
                    return
                display_path = os.path.basename(audio_path)
            else:
                display_path = audio_path
            
            self.current_tab.display_message(f"📁 {display_path}", is_bot=True)
            
            if not is_local_file:
                print(f"[GUI DEBUG display_audio] URL audio not supported")
                self.current_tab.display_message("[INFO] Audio playback from URLs not yet supported (file-based only)", is_bot=True)
                return
            
            # Open audio file with system player in background thread
            def play_audio():
                try:
                    print(f"[GUI DEBUG play_audio] Opening audio: {audio_path}")
                    print(f"[GUI DEBUG play_audio] File exists: {os.path.exists(audio_path)}")
                    
                    # Open with system default player
                    if sys.platform == 'win32':
                        os.startfile(audio_path)
                    elif sys.platform == 'darwin':
                        subprocess.run(['open', audio_path])
                    else:
                        subprocess.run(['xdg-open', audio_path])
                    
                    self.current_tab.display_message("[▶ Opening in system player...]", is_bot=True)
                    
                    # Wait approximate duration
                    import time
                    time.sleep(duration + 1)
                    
                    self.current_tab.display_message("[✓ Done]", is_bot=True)
                    print(f"[GUI DEBUG play_audio] Audio opened")
                except Exception as e:
                    print(f"[GUI DEBUG play_audio] Error: {e}")
                    import traceback
                    traceback.print_exc()
                    self.current_tab.display_message(f"[ERROR] Could not open audio: {e}", is_bot=True)
            
            thread = Thread(target=play_audio, daemon=True)
            thread.start()
            
        except Exception as e:
            print(f"[GUI DEBUG display_audio] Error: {e}")
            traceback.print_exc()
            self.current_tab.display_message(f"[AUDIO ERROR]\n{audio_path}\n[Error: {e}]", is_bot=True)
    
    def reset_state(self):
        """Reset bot state."""
        if not self.current_tab or not self.current_tab.tester:
            messagebox.showwarning("Bot Not Loaded", "Please load a bot first.")
            return
        
        try:
            cleared_count = 0
            # Only clear user-defined state variables, not module internals
            for var_name, var_value in self.current_tab.tester.bot_module.__dict__.items():
                # Skip private/dunder variables and common module attributes
                if var_name.startswith('_'):
                    continue
                # Only clear dicts that look like state (not imports or functions)
                if isinstance(var_value, dict) and not callable(var_value):
                    try:
                        var_value.clear()
                        cleared_count += 1
                    except Exception as e:
                        print(f"[DEBUG] Could not clear {var_name}: {e}")
                        continue
            self.current_tab.display_message(f"[INFO] Bot state cleared ({cleared_count} dictionaries)", is_bot=True)
        except Exception as e:
            print(f"[ERROR] reset_state error: {e}")
            import traceback
            traceback.print_exc()
            self.current_tab.display_message(f"[ERROR] Failed to reset state: {e}", is_bot=True)


def main():
    try:
        root = tk.Tk()
        
        # Check for command-line arguments for drag-and-drop support
        initial_bot_path = None
        if len(sys.argv) > 1:
            initial_bot_path = sys.argv[1]
            print(f"[GUI] Loading bot from command-line argument: {initial_bot_path}")
        
        gui = SimpleBotTesterGUI(root, initial_bot_path)
        print("[GUI] Starting mainloop...")
        root.mainloop()
        print("[GUI] Mainloop finished normally")
    except Exception as e:
        print(f"[GUI FATAL ERROR] {e}")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    main()

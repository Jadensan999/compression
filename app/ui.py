"""Interface graphique Tkinter, en une seule fenêtre."""

from __future__ import annotations

import queue
import tempfile
import threading
from pathlib import Path
from typing import Any

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from app.auto_compress import auto_compress, verify_bin
from app.bin_container import BinContainerError, read_header
from app.compress_audio import decompress_audio
from app.compress_image import decompress_image
from app.compress_video import decompress_video
from app.lossless import decompress_lossless
from app.media import UnsupportedMediaError, detect_media
from app.results import CompressionResult

TARGET_REDUCTION = 70.0


def _set_text(widget: tk.Text, text: str) -> None:
    widget.configure(state=tk.NORMAL)
    widget.delete("1.0", tk.END)
    widget.insert(tk.END, text)
    widget.configure(state=tk.DISABLED)


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Outil de compression multimédia")
        self.geometry("980x720")
        self.minsize(920, 680)

        self.events: queue.Queue[tuple[Any, ...]] = queue.Queue()
        self.media_path: Path | None = None
        self.media_info = None
        self.preview_photo: ImageTk.PhotoImage | None = None

        self.output_dir = tk.StringVar()
        self.bin_path = tk.StringVar()
        self.verify_original_path = tk.StringVar()
        self.status = tk.StringVar(value="Prêt.")

        self._build_widgets()
        self.after(100, self._poll_events)

    def _build_widgets(self) -> None:
        root = ttk.Frame(self, padding=10)
        root.pack(fill=tk.BOTH, expand=True)

        header = ttk.Frame(root)
        header.pack(fill=tk.X, pady=(0, 8))
        ttk.Button(header, text="Importer un média", command=self._import_media).pack(side=tk.LEFT)
        ttk.Label(header, textvariable=self.status, foreground="#444444").pack(side=tk.RIGHT)

        top = ttk.Frame(root)
        top.pack(fill=tk.BOTH, expand=True)
        for column in range(3):
            top.columnconfigure(column, weight=1, uniform="col")

        preview = ttk.LabelFrame(top, text="Aperçu", padding=6)
        preview.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.preview_label = ttk.Label(preview, text="Aucun média importé", anchor=tk.CENTER)
        self.preview_label.pack(fill=tk.BOTH, expand=True)

        information = ttk.LabelFrame(top, text="Informations sur le fichier", padding=6)
        information.grid(row=0, column=1, sticky="nsew", padx=6)
        self.info_text = tk.Text(information, height=10, wrap=tk.WORD, state=tk.DISABLED)
        self.info_text.pack(fill=tk.BOTH, expand=True)

        strategy = ttk.LabelFrame(top, text="Stratégie automatique", padding=6)
        strategy.grid(row=0, column=2, sticky="nsew", padx=(6, 0))
        self.strategy_text = tk.Text(strategy, height=10, wrap=tk.WORD, state=tk.DISABLED)
        self.strategy_text.pack(fill=tk.BOTH, expand=True)
        _set_text(
            self.strategy_text,
            "Le programme choisit automatiquement la méthode la plus adaptée.\n\n"
            "• Texte/document : sans perte uniquement.\n"
            "• Image/vidéo : avec perte uniquement.\n"
            "• Audio : avec perte.\n"
            f"• Objectif : réduction >= {TARGET_REDUCTION:.0f} % quand c'est atteignable.\n"
            "• Vérification après compression : décompression + contrôle réel.",
        )

        output = ttk.LabelFrame(root, text="Sortie du fichier .bin", padding=6)
        output.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(output, text="Dossier :").pack(side=tk.LEFT)
        ttk.Entry(output, textvariable=self.output_dir).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        ttk.Button(output, text="Parcourir", command=self._browse_output).pack(side=tk.LEFT)

        progress_row = ttk.Frame(root)
        progress_row.pack(fill=tk.X, pady=(8, 0))
        self.compress_button = ttk.Button(
            progress_row, text="Compresser automatiquement", command=self._start_compression, state=tk.DISABLED
        )
        self.compress_button.pack(side=tk.LEFT)
        self.progress = ttk.Progressbar(progress_row, mode="determinate", maximum=100, length=400)
        self.progress.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=8)

        results = ttk.LabelFrame(root, text="Statistiques et comparaison avant / après", padding=6)
        results.pack(fill=tk.BOTH, expand=True, pady=(8, 0))
        self.results_text = tk.Text(results, height=9, wrap=tk.WORD, state=tk.DISABLED)
        self.results_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar = ttk.Scrollbar(results, command=self.results_text.yview)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.results_text.configure(yscrollcommand=scrollbar.set)

        decompression = ttk.LabelFrame(root, text="Décompresser / vérifier un fichier .bin", padding=6)
        decompression.pack(fill=tk.X, pady=(8, 0))
        row1 = ttk.Frame(decompression)
        row1.pack(fill=tk.X)
        ttk.Button(row1, text="Choisir un .bin", command=self._browse_bin).pack(side=tk.LEFT)
        ttk.Entry(row1, textvariable=self.bin_path).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        self.decompress_button = ttk.Button(
            row1, text="Décompresser", command=self._start_decompression, state=tk.DISABLED
        )
        self.decompress_button.pack(side=tk.LEFT)

        row2 = ttk.Frame(decompression)
        row2.pack(fill=tk.X, pady=(6, 0))
        ttk.Button(row2, text="Fichier original (optionnel)", command=self._browse_verify_original).pack(side=tk.LEFT)
        ttk.Entry(row2, textvariable=self.verify_original_path).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        self.verify_button = ttk.Button(row2, text="Vérifier le .bin", command=self._start_verification, state=tk.DISABLED)
        self.verify_button.pack(side=tk.LEFT)

    def _import_media(self) -> None:
        path = filedialog.askopenfilename(title="Choisir une image, une vidéo, un audio ou un document")
        if path:
            self.set_media(Path(path))

    def set_media(self, path: Path) -> None:
        try:
            info = detect_media(path)
        except (UnsupportedMediaError, OSError) as error:
            messagebox.showerror("Média non reconnu", str(error))
            return

        self.media_path = info.path
        self.media_info = info
        self.output_dir.set(str(info.path.parent))
        self.progress["value"] = 0
        self.status.set(f"{info.media_type} chargé : {info.path.name}")
        self._show_information()
        self._show_preview()
        self._show_strategy()
        _set_text(self.results_text, "Aucune compression effectuée pour ce média.")
        self.compress_button.configure(state=tk.NORMAL)

    def _show_information(self) -> None:
        info = self.media_info
        lines = [
            f"Type détecté : {info.media_type}",
            f"Extension d'origine : {info.extension or '(aucune)'}",
            f"Taille originale : {info.size:,} octets",
            f"Détection : {info.detected_by}",
        ]
        for key, value in info.metadata.items():
            if value not in (None, ""):
                lines.append(f"{key} : {value}")
        _set_text(self.info_text, "\n".join(lines))

    def _show_strategy(self) -> None:
        info = self.media_info
        if info.media_type == "document":
            mode = "Sans perte uniquement (texte/document)."
        elif info.media_type in {"image", "video"}:
            mode = "Avec perte uniquement (image/vidéo)."
        else:
            mode = "Avec perte (audio)."
        _set_text(
            self.strategy_text,
            f"{mode}\n\n"
            f"Objectif de réduction : >= {TARGET_REDUCTION:.0f} %.\n"
            "Le programme teste plusieurs codecs/paramètres compatibles, mesure la qualité réelle, "
            "vérifie la décompression du .bin et garde le meilleur résultat conforme. "
            "Si l'objectif 70 % est impossible, le résultat est signalé clairement.",
        )

    def _show_preview(self) -> None:
        info = self.media_info
        self.preview_photo = None
        image_path: Path | None = None
        caption = ""

        if info.media_type == "image":
            image_path = info.path
        elif info.media_type == "video":
            try:
                with tempfile.TemporaryDirectory() as temporary:
                    frame = Path(temporary) / "apercu.png"
                    from app import ffmpeg_tools

                    ffmpeg_tools.run(
                        ["ffmpeg", "-y", "-v", "error", "-i", str(info.path), "-frames:v", "1", str(frame)]
                    )
                    if frame.exists():
                        image_path = frame
            except Exception:
                caption = "Aperçu vidéo indisponible."
        elif info.media_type == "document":
            caption = info.path.read_text(encoding="utf-8", errors="replace")[:400] or "Document vide"
        else:
            caption = f"Fichier audio\n{info.path.name}"

        if image_path is not None:
            try:
                with Image.open(image_path) as image:
                    image.thumbnail((340, 240))
                    self.preview_photo = ImageTk.PhotoImage(image.copy())
                self.preview_label.configure(image=self.preview_photo, text="")
                return
            except Exception as error:
                caption = f"Aperçu indisponible : {error}"
        self.preview_label.configure(image="", text=caption)

    def _browse_output(self) -> None:
        directory = filedialog.askdirectory(title="Dossier de sortie du .bin")
        if directory:
            self.output_dir.set(directory)

    def _start_compression(self) -> None:
        if self.media_path is None or self.media_info is None:
            return
        directory = Path(self.output_dir.get() or self.media_path.parent)
        if not directory.is_dir():
            messagebox.showerror("Sortie", f"Dossier introuvable : {directory}")
            return
        self.compress_button.configure(state=tk.DISABLED)
        self.progress["value"] = 0
        self.status.set("Compression automatique en cours…")
        threading.Thread(target=self._compress_worker, args=(directory,), daemon=True).start()

    def _compress_worker(self, directory: Path) -> None:
        try:
            def report(fraction: float, message: str) -> None:
                self.events.put(("progress", fraction, message))

            destination = directory / f"{self.media_path.stem}.bin"
            result = auto_compress(
                self.media_path,
                destination,
                target_reduction_percent=TARGET_REDUCTION,
                progress=report,
            )
            self.events.put(("results", [result], []))
        except Exception as error:
            self.events.put(("results", [], [str(error)]))
        finally:
            self.events.put(("finished",))

    def _show_results(self, results: list[CompressionResult], errors: list[str]) -> None:
        lines: list[str] = []
        for result in results:
            quality = result.quality.summary() if result.quality is not None else "Sans perte : octets comparés après décodage"
            lines.extend(
                [
                    f"[{result.codec}] {result.container}",
                    f"  Avant : {result.original_size:,} octets | Après : {result.compressed_size:,} octets"
                    f" | Réduction : {result.reduction_percent:.1f} %",
                    f"  Conteneur : {result.container_size:,} octets | Temps : {result.elapsed_seconds:.2f} s",
                    f"  Qualité : {quality}",
                    f"  Objectif {TARGET_REDUCTION:.0f} % : {'ATTEINT' if result.reduction_ok else 'NON ATTEINT'}",
                    f"  Conformité : {'CONFORME' if result.conform else 'NON CONFORME'}",
                ]
            )
            if result.note:
                lines.append(f"  Note : {result.note}")
            lines.append("")
        for error in errors:
            lines.append(f"Erreur : {error}")
        _set_text(self.results_text, "\n".join(lines) or "Aucun résultat.")

    # ---------- Décompression / vérification ----------

    def _browse_bin(self) -> None:
        path = filedialog.askopenfilename(title="Choisir un fichier .bin", filetypes=[(".bin", "*.bin")])
        if not path:
            return
        self.bin_path.set(path)
        self.decompress_button.configure(state=tk.NORMAL)
        self.verify_button.configure(state=tk.NORMAL)
        try:
            header = read_header(path)
            self.status.set(f".bin : {header['media_type']} / {header['codec']} / {header['original_extension']}")
        except BinContainerError as error:
            self.status.set(f"Conteneur invalide : {error}")
            self.decompress_button.configure(state=tk.DISABLED)
            self.verify_button.configure(state=tk.DISABLED)

    def _browse_verify_original(self) -> None:
        path = filedialog.askopenfilename(title="Choisir le fichier original pour comparaison")
        if path:
            self.verify_original_path.set(path)

    def _start_decompression(self) -> None:
        path = Path(self.bin_path.get())
        try:
            header = read_header(path)
        except BinContainerError as error:
            messagebox.showerror("Conteneur .bin", str(error))
            return
        extension = header["original_extension"] or ".bin"
        target = filedialog.asksaveasfilename(
            title="Enregistrer le média restauré",
            initialfile=f"{path.stem}_restaure{extension}",
            defaultextension=extension,
        )
        if not target:
            return
        self.decompress_button.configure(state=tk.DISABLED)
        self.status.set("Décompression en cours…")
        threading.Thread(
            target=self._decompress_worker, args=(path, Path(target), header["media_type"]), daemon=True
        ).start()

    def _decompress_worker(self, source: Path, target: Path, media_type: str) -> None:
        try:
            if media_type == "image":
                output = decompress_image(source, target)
            elif media_type == "audio":
                output = decompress_audio(source, target)
            elif media_type == "video":
                output = decompress_video(source, target)
            else:
                output = decompress_lossless(source, target)
            self.events.put(("decompressed", str(output)))
        except Exception as error:
            self.events.put(("error", str(error)))
        finally:
            self.events.put(("finished_decompression",))

    def _start_verification(self) -> None:
        bin_path = Path(self.bin_path.get())
        original_text = self.verify_original_path.get().strip()
        original = Path(original_text) if original_text else None
        self.verify_button.configure(state=tk.DISABLED)
        self.status.set("Vérification du .bin…")
        threading.Thread(target=self._verify_worker, args=(bin_path, original), daemon=True).start()

    def _verify_worker(self, bin_path: Path, original: Path | None) -> None:
        try:
            result = verify_bin(bin_path, original)
            self.events.put(("verified", result))
        except Exception as error:
            self.events.put(("error", str(error)))
        finally:
            self.events.put(("finished_verification",))

    def _poll_events(self) -> None:
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            kind = event[0]
            if kind == "progress":
                self.progress["value"] = event[1] * 100
                self.status.set(event[2])
            elif kind == "results":
                self._show_results(event[1], event[2])
            elif kind == "decompressed":
                self.status.set(f"Média restauré : {event[1]}")
            elif kind == "verified":
                result = event[1]
                state = "OK" if result["ok"] else "ÉCHEC"
                details = result["message"]
                if result["quality"] is not None:
                    details += f"\n{result['quality'].summary()}"
                _set_text(self.results_text, f"Vérification du .bin : {state}\n{details}")
                self.status.set(f"Vérification : {state}")
            elif kind == "error":
                messagebox.showerror("Erreur", event[1])
            elif kind == "finished":
                self.compress_button.configure(state=tk.NORMAL)
                self.progress["value"] = 100
            elif kind == "finished_decompression":
                self.decompress_button.configure(state=tk.NORMAL)
            elif kind == "finished_verification":
                self.verify_button.configure(state=tk.NORMAL)
        self.after(100, self._poll_events)


def main() -> None:
    App().mainloop()


if __name__ == "__main__":
    main()
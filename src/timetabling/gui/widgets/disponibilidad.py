"""Creado con Claude.

Editor de disponibilidad (§17): cuadrícula de días × intervalos de 5 min. Se arrastra un
rectángulo para marcar disponible (verde), preferible no (naranja) o no disponible (gris); al
soltar se marca todo el rectángulo, sin huecos. Con «ajustar» (por defecto), cada marca se
extiende a las franjas completas de los niveles del profesor; sin él, se marcan intervalos de
5 min. Un clic (o arrastre) en el encabezado de los días marca días completos; en la columna de
horas, esa hora en toda la semana. Bandas tenues muestran las franjas de referencia, con su
número si son de un solo nivel. También se maneja con el teclado (flechas y espacio). Cada
estado lleva además un patrón, para quien no distingue colores.
"""

from collections.abc import Sequence
from typing import Literal

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from timetabling.dominio.modelos import Disponibilidad, TipoDisponibilidad
from timetabling.dominio.tiempo import Dia, a_hhmm
from timetabling.nucleo.franjas import Franja

PASO = 5
ALTO_FILA = 4
MARGEN_IZQ = 44
MARGEN_SUP = 20
COLORES: dict[TipoDisponibilidad, QColor] = {
    "disponible": QColor("#66BB6A"),
    "preferible_no": QColor("#FFA726"),
    "no_disponible": QColor("#9E9E9E"),
}
PATRONES: dict[TipoDisponibilidad, Qt.BrushStyle] = {
    "disponible": Qt.BrushStyle.SolidPattern,
    "preferible_no": Qt.BrushStyle.Dense4Pattern,
    "no_disponible": Qt.BrushStyle.BDiagPattern,
}
NOMBRES: dict[TipoDisponibilidad, str] = {
    "disponible": "Disponible",
    "preferible_no": "Preferible no",
    "no_disponible": "No disponible",
}

Zona = Literal["rejilla", "dias", "horas"]
"""Dónde empezó el arrastre: en la rejilla, en el encabezado de los días (días completos) o
en la columna de horas (toda la semana)."""


class EditorDisponibilidad(QWidget):
    cambiado = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.dias: list[Dia] = ["L", "M", "X", "J", "V"]
        self.inicio = 7 * 60
        self.fin = 15 * 60
        self.bandas: list[Franja] = []
        self.celdas: dict[tuple[Dia, int], TipoDisponibilidad] = {}
        self.herramienta: TipoDisponibilidad | None = "disponible"
        self.ajustar = True
        """Extender cada marca a las franjas completas (si hay bandas)."""
        self.cursor = (0, 0)
        self._bordes: dict[str, list[int]] = {}
        self._arrastre: tuple[Zona, tuple[int, int], tuple[int, int]] | None = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Editor de disponibilidad")
        self.setToolTip(
            "Arrastre para marcar un rectángulo. Clic en un día marca el día completo; clic en "
            "una hora, esa hora toda la semana. Flechas para moverse y espacio para marcar con "
            "el teclado."
        )

    # ------------------------------------------------------------------ configuración

    def configurar(
        self, dias: Sequence[Dia], inicio: int, fin: int, bandas: Sequence[Franja]
    ) -> None:
        self.dias = list(dias) or ["L", "M", "X", "J", "V"]
        self.inicio = (inicio // PASO) * PASO
        self.fin = -(-fin // PASO) * PASO
        self.bandas = list(bandas)
        self._bordes = {}
        for franja in self.bandas:
            self._bordes.setdefault(franja.dia, []).extend([franja.inicio, franja.fin])
        for dia, bordes in self._bordes.items():
            self._bordes[dia] = sorted({self.inicio, self.fin, *bordes})
        self.cursor = (min(self.cursor[0], len(self.dias) - 1), min(self.cursor[1], self.filas - 1))
        self.setFixedHeight(MARGEN_SUP + self.filas * ALTO_FILA + 2)
        self.update()

    @property
    def filas(self) -> int:
        return max(1, (self.fin - self.inicio) // PASO)

    def sizeHint(self) -> QSize:  # noqa: N802 - API de Qt
        return QSize(MARGEN_IZQ + 90 * len(self.dias), MARGEN_SUP + self.filas * ALTO_FILA + 2)

    # ------------------------------------------------------------------ datos

    def poner(self, disponibilidad: Sequence[Disponibilidad]) -> None:
        self.celdas = {}
        for rango in disponibilidad:
            for minuto in range((rango.inicio // PASO) * PASO, rango.fin, PASO):
                self.celdas[(rango.dia, minuto)] = rango.tipo
        self.update()

    def leer(self) -> list[Disponibilidad]:
        """Une las celdas consecutivas del mismo tipo en rangos."""
        resultado: list[Disponibilidad] = []
        for dia in [d for d in ("L", "M", "X", "J", "V", "S", "D")]:
            minutos = sorted(m for (d, m) in self.celdas if d == dia)
            inicio: int | None = None
            tipo: TipoDisponibilidad | None = None
            anterior = -PASO * 2
            for minuto in minutos:
                actual = self.celdas[(dia, minuto)]  # type: ignore[index]
                if inicio is not None and (minuto != anterior + PASO or actual != tipo):
                    resultado.append(Disponibilidad(dia=dia, inicio=inicio, fin=anterior + PASO,
                                                    tipo=tipo))  # type: ignore[arg-type]  # fmt: skip
                    inicio = None
                if inicio is None:
                    inicio, tipo = minuto, actual
                anterior = minuto
            if inicio is not None:
                resultado.append(Disponibilidad(dia=dia, inicio=inicio, fin=anterior + PASO,
                                                tipo=tipo))  # type: ignore[arg-type]  # fmt: skip
        return resultado

    def _poner_rango(
        self, dia: Dia, desde: int, hasta: int, tipo: TipoDisponibilidad | None
    ) -> bool:
        """Marca (o borra con `None`) sin avisar. Devuelve si algo cambió."""
        cambio = False
        for minuto in range((desde // PASO) * PASO, hasta, PASO):
            clave = (dia, minuto)
            if tipo is None:
                cambio = self.celdas.pop(clave, None) is not None or cambio
            elif self.celdas.get(clave) != tipo:
                self.celdas[clave] = tipo
                cambio = True
        return cambio

    def marcar(self, dia: Dia, desde: int, hasta: int, tipo: TipoDisponibilidad | None) -> None:
        """Marca (o borra con `None`) el rango `[desde, hasta)` de un día, tal cual."""
        self._poner_rango(dia, desde, hasta, tipo)
        self.update()
        self.cambiado.emit()

    def copiar_dia(self, origen: Dia) -> None:
        """Copia el día a toda la semana."""
        del_dia = {m: t for (d, m), t in self.celdas.items() if d == origen}
        self.celdas = {(dia, m): t for dia in self.dias for m, t in del_dia.items()} | {
            k: v for k, v in self.celdas.items() if k[0] not in self.dias
        }
        self.update()
        self.cambiado.emit()

    def limpiar(self) -> None:
        self.celdas = {}
        self.update()
        self.cambiado.emit()

    @property
    def dia_actual(self) -> Dia:
        return self.dias[min(self.cursor[0], len(self.dias) - 1)]

    # ------------------------------------------------------------------ ajuste a franjas

    def segmento(self, dia: Dia, minuto: int) -> tuple[int, int]:
        """El tramo que marca un clic en `minuto`: la franja (o el hueco entre franjas) que lo
        contiene, si se ajusta y hay bandas ese día; si no, el intervalo de 5 min."""
        celda = (minuto, minuto + PASO)
        bordes = self._bordes.get(dia)
        if not self.ajustar or not bordes:
            return celda
        for a, b in zip(bordes, bordes[1:], strict=False):
            if a <= minuto < b:
                return a, b
        return celda

    def rangos_de(
        self, columnas: tuple[int, int], filas: tuple[int, int]
    ) -> list[tuple[Dia, int, int]]:
        """Los rangos que marca el rectángulo entre dos columnas y dos filas, ya ajustados."""
        c1, c2 = sorted(columnas)
        f1, f2 = sorted(filas)
        m1, m2 = self.inicio + f1 * PASO, self.inicio + f2 * PASO
        rangos = []
        for columna in range(c1, c2 + 1):
            dia = self.dias[columna]
            rangos.append((dia, self.segmento(dia, m1)[0], self.segmento(dia, m2)[1]))
        return rangos

    def marcar_rectangulo(self, columnas: tuple[int, int], filas: tuple[int, int]) -> None:
        cambio = False
        for dia, desde, hasta in self.rangos_de(columnas, filas):
            cambio = self._poner_rango(dia, desde, hasta, self.herramienta) or cambio
        self.update()
        if cambio:
            self.cambiado.emit()

    # ------------------------------------------------------------------ geometría

    def _ancho_columna(self) -> float:
        return max(20.0, (self.width() - MARGEN_IZQ) / max(1, len(self.dias)))

    def _columna_en(self, x: int) -> int:
        return min(max(int((x - MARGEN_IZQ) // self._ancho_columna()), 0), len(self.dias) - 1)

    def _fila_en(self, y: int) -> int:
        return min(max((y - MARGEN_SUP) // ALTO_FILA, 0), self.filas - 1)

    def _celda_en(self, punto: QPoint) -> tuple[int, int] | None:
        columna = int((punto.x() - MARGEN_IZQ) // self._ancho_columna())
        fila = (punto.y() - MARGEN_SUP) // ALTO_FILA
        if 0 <= columna < len(self.dias) and 0 <= fila < self.filas:
            return columna, fila
        return None

    def _zona_en(self, punto: QPoint) -> Zona | None:
        x, y = punto.x(), punto.y()
        if x >= MARGEN_IZQ and y < MARGEN_SUP:
            return "dias"
        if x < MARGEN_IZQ and MARGEN_SUP <= y < MARGEN_SUP + self.filas * ALTO_FILA:
            return "horas"
        return "rejilla" if self._celda_en(punto) is not None else None

    def _rect(self, columna: int, fila_inicio: int, fila_fin: int) -> QRect:
        ancho = self._ancho_columna()
        return QRect(
            int(MARGEN_IZQ + columna * ancho) + 1,
            MARGEN_SUP + fila_inicio * ALTO_FILA,
            int(ancho) - 2,
            (fila_fin - fila_inicio) * ALTO_FILA,
        )

    def _rect_minutos(self, columna: int, desde: int, hasta: int) -> QRect:
        fi = max((desde - self.inicio) // PASO, 0)
        ff = min(-(-(hasta - self.inicio) // PASO), self.filas)
        return self._rect(columna, fi, ff)

    def _seleccion(self) -> tuple[tuple[int, int], tuple[int, int]] | None:
        """Columnas y filas del rectángulo que se está arrastrando."""
        if self._arrastre is None:
            return None
        zona, (c1, f1), (c2, f2) = self._arrastre
        if zona == "dias":
            return (c1, c2), (0, self.filas - 1)
        if zona == "horas":
            return (0, len(self.dias) - 1), (f1, f2)
        return (c1, c2), (f1, f2)

    # ------------------------------------------------------------------ eventos

    def mousePressEvent(self, evento: QMouseEvent) -> None:  # noqa: N802 - API de Qt
        if evento.button() != Qt.MouseButton.LeftButton:
            return
        punto = evento.position().toPoint()
        zona = self._zona_en(punto)
        if zona is None:
            return
        celda = (self._columna_en(punto.x()), self._fila_en(punto.y()))
        if zona == "rejilla":
            self.cursor = celda
        self._arrastre = (zona, celda, celda)
        self.update()

    def mouseMoveEvent(self, evento: QMouseEvent) -> None:  # noqa: N802 - API de Qt
        if self._arrastre is None or not evento.buttons() & Qt.MouseButton.LeftButton:
            return
        punto = evento.position().toPoint()
        celda = (self._columna_en(punto.x()), self._fila_en(punto.y()))
        zona, inicio, _ = self._arrastre
        if zona == "rejilla":
            self.cursor = celda
        self._arrastre = (zona, inicio, celda)
        self.update()

    def mouseReleaseEvent(self, evento: QMouseEvent) -> None:  # noqa: N802 - API de Qt
        if self._arrastre is None:
            return
        punto = evento.position().toPoint()
        zona, inicio, _ = self._arrastre
        self._arrastre = (zona, inicio, (self._columna_en(punto.x()), self._fila_en(punto.y())))
        seleccion = self._seleccion()
        self._arrastre = None
        if seleccion is not None:
            self.marcar_rectangulo(*seleccion)

    def keyPressEvent(self, evento: QKeyEvent) -> None:  # noqa: N802 - API de Qt
        columna, fila = self.cursor
        teclas = {
            Qt.Key.Key_Left: (-1, 0),
            Qt.Key.Key_Right: (1, 0),
            Qt.Key.Key_Up: (0, -1),
            Qt.Key.Key_Down: (0, 1),
        }
        if evento.key() in teclas:
            dx, dy = teclas[evento.key()]  # type: ignore[index]
            if dy and self.ajustar:
                # Con ajuste, el cursor salta de franja en franja.
                desde, hasta = self.segmento(self.dias[columna], self.inicio + fila * PASO)
                destino = hasta if dy > 0 else desde - PASO
                fila = (destino - self.inicio) // PASO
                dy = 0
            self.cursor = (
                min(max(columna + dx, 0), len(self.dias) - 1),
                min(max(fila + dy, 0), self.filas - 1),
            )
            if evento.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self.marcar_rectangulo((self.cursor[0],) * 2, (self.cursor[1],) * 2)
            self.update()
        elif evento.key() == Qt.Key.Key_Space:
            self.marcar_rectangulo((columna, columna), (fila, fila))
        else:
            super().keyPressEvent(evento)

    def paintEvent(self, _evento: QPaintEvent) -> None:  # noqa: N802 - API de Qt
        p = QPainter(self)
        p.fillRect(self.rect(), self.palette().base())
        ancho = self._ancho_columna()
        texto = self.palette().text().color()
        # Bandas de referencia de las franjas de cada nivel; con un solo nivel, numeradas.
        banda = QColor(100, 149, 237, 40)
        borde_banda = QColor(100, 149, 237, 110)
        un_nivel = len({f.nivel_id for f in self.bandas}) == 1
        fuente = QFont(self.font())
        fuente.setPointSizeF(max(6.0, fuente.pointSizeF() * 0.75))
        for franja in self.bandas:
            if franja.dia in self.dias:
                rect = self._rect_minutos(self.dias.index(franja.dia), franja.inicio, franja.fin)
                p.fillRect(rect, banda)
                if self.ajustar:
                    p.setPen(QPen(borde_banda))
                    p.drawLine(rect.topLeft(), rect.topRight())
        # Celdas marcadas.
        for (dia, minuto), tipo in self.celdas.items():
            if dia in self.dias and self.inicio <= minuto < self.fin:
                fila = (minuto - self.inicio) // PASO
                rect = self._rect(self.dias.index(dia), fila, fila + 1)
                p.fillRect(rect, QBrush(COLORES[tipo], PATRONES[tipo]))
        if un_nivel:
            p.setFont(fuente)
            p.setPen(QPen(texto))
            for franja in self.bandas:
                if franja.dia in self.dias:
                    rect = self._rect_minutos(
                        self.dias.index(franja.dia), franja.inicio, franja.fin
                    )
                    if rect.height() >= 12:
                        p.drawText(rect.adjusted(3, 1, -2, 0),
                                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                                   f"{franja.indice + 1}ª")  # fmt: skip
            p.setFont(self.font())
        # Rectángulo que se está arrastrando.
        seleccion = self._seleccion()
        if seleccion is not None:
            color = QColor(COLORES[self.herramienta]) if self.herramienta else QColor("#E53935")
            relleno = QColor(color)
            relleno.setAlpha(90)
            p.setPen(QPen(color.darker(130), 2, Qt.PenStyle.DashLine))
            for dia, desde, hasta in self.rangos_de(*seleccion):
                rect = self._rect_minutos(self.dias.index(dia), desde, hasta)
                p.fillRect(rect, relleno)
                p.drawRect(rect)
        # Rejilla por hora y encabezados.
        p.setPen(QPen(texto))
        for j, dia in enumerate(self.dias):
            p.drawText(QRect(int(MARGEN_IZQ + j * ancho), 0, int(ancho), MARGEN_SUP),
                       Qt.AlignmentFlag.AlignCenter, dia)  # fmt: skip
        p.setPen(QPen(QColor(0, 0, 0, 60)))
        for fila in range(0, self.filas + 1):
            minuto = self.inicio + fila * PASO
            if minuto % 60 == 0:
                y = MARGEN_SUP + fila * ALTO_FILA
                p.drawLine(MARGEN_IZQ, y, self.width(), y)
                p.setPen(QPen(texto))
                p.drawText(QRect(0, y - 8, MARGEN_IZQ - 4, 16),
                           Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                           a_hhmm(minuto))  # fmt: skip
                p.setPen(QPen(QColor(0, 0, 0, 60)))
        # Cursor del teclado (el tramo que marcaría el espacio).
        if self.hasFocus() and self._arrastre is None:
            p.setPen(QPen(texto, 2))
            columna, fila = self.cursor
            desde, hasta = self.segmento(self.dias[columna], self.inicio + fila * PASO)
            p.drawRect(self._rect_minutos(columna, desde, hasta))
        p.end()

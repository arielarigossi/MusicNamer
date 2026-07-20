import sys

from PyQt5.QtWidgets import QApplication

from .gui import AudioRenamerGUI


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    window = AudioRenamerGUI()
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()

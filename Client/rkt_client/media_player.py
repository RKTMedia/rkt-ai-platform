"""Optional first-party Qt audio/video preview window, using local downloaded file only."""
import sys
from pathlib import Path

def main():
    from PySide6.QtCore import Qt,QUrl
    from PySide6.QtWidgets import QApplication,QWidget,QVBoxLayout,QHBoxLayout,QPushButton,QSlider,QLabel
    from PySide6.QtMultimedia import QMediaPlayer,QAudioOutput
    from PySide6.QtMultimediaWidgets import QVideoWidget
    if len(sys.argv)!=2 or not Path(sys.argv[1]).is_file():raise SystemExit('Local file required')
    app=QApplication(sys.argv[:1]);w=QWidget();w.setWindowTitle('RKT AI · Медиаплеер');w.resize(900,600);layout=QVBoxLayout(w);video=QVideoWidget();layout.addWidget(video,1)
    player=QMediaPlayer(w);audio=QAudioOutput(w);player.setAudioOutput(audio);player.setVideoOutput(video);audio.setVolume(.6)
    row=QHBoxLayout();layout.addLayout(row);play=QPushButton('Воспроизвести');pause=QPushButton('Пауза');stop=QPushButton('Стоп');slider=QSlider(Qt.Orientation.Horizontal);volume=QSlider(Qt.Orientation.Horizontal);volume.setRange(0,100);volume.setValue(60);volume.setMaximumWidth(110)
    for widget in (play,pause,stop,slider,QLabel('Громкость'),volume):row.addWidget(widget)
    status=QLabel();layout.addWidget(status);play.clicked.connect(player.play);pause.clicked.connect(player.pause);stop.clicked.connect(player.stop);slider.sliderMoved.connect(player.setPosition);player.durationChanged.connect(lambda d:slider.setRange(0,d));player.positionChanged.connect(lambda p:slider.setValue(p) if not slider.isSliderDown() else None);volume.valueChanged.connect(lambda n:audio.setVolume(n/100));player.errorOccurred.connect(lambda _,message:status.setText(message));player.setSource(QUrl.fromLocalFile(str(Path(sys.argv[1]).resolve())));w.show();result=app.exec();player.stop();return result
if __name__=='__main__':raise SystemExit(main())

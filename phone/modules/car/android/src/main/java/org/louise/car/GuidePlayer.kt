package org.louise.car

import android.os.Looper
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.SimpleBasePlayer
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture

/** THE GUIDE AS A PLAYER, the form Android Auto draws: play, pause, next, and what is told of now.
 *  It makes no sound: the app reads aloud itself, and this says and steers what it does. */
class GuidePlayer(looper: Looper) : SimpleBasePlayer(looper) {
  /** Play was pressed with no guide on: said until one is. */
  private var refused = false

  fun changed() {
    if (Car.shown.state != "off") refused = false
    invalidateState()
  }

  fun refuse() {
    refused = true
    invalidateState()
  }

  override fun getState(): State {
    val now = Car.shown
    val on = now.state != "off"
    val state = State.Builder().setAvailableCommands(COMMANDS)
      .setPlaylist(listOf(MediaItemData.Builder("guide").setMediaItem(item(now, Car.map)).setIsSeekable(false).setIsDynamic(true).build()))
      .setPlayWhenReady(on && now.state != "held", Player.PLAY_WHEN_READY_CHANGE_REASON_USER_REQUEST)
      .setPlaybackState(if (on) Player.STATE_READY else Player.STATE_IDLE)
    if (refused) state.setPlayerError(PlaybackException(OPEN, null, PlaybackException.ERROR_CODE_INVALID_STATE))
    return state.build()
  }

  override fun handleSetPlayWhenReady(playWhenReady: Boolean) = pressed(if (playWhenReady) "go" else "hold")

  override fun handleStop() = pressed("hold")

  override fun handlePrepare(): ListenableFuture<*> = Futures.immediateVoidFuture()

  /** What is asked for was read in the service's callback (its words, or the guide): there is one thing to play. */
  override fun handleSetMediaItems(mediaItems: List<MediaItem>, startIndex: Int, startPositionMs: Long): ListenableFuture<*> =
    Futures.immediateVoidFuture()

  override fun handleSeek(mediaItemIndex: Int, positionMs: Long, seekCommand: Int): ListenableFuture<*> =
    if (seekCommand == Player.COMMAND_SEEK_TO_NEXT || seekCommand == Player.COMMAND_SEEK_TO_NEXT_MEDIA_ITEM) pressed("next")
    else Futures.immediateVoidFuture()

  override fun handleRelease(): ListenableFuture<*> = Futures.immediateVoidFuture()

  private fun pressed(command: String): ListenableFuture<*> {
    if (!Car.press(command) && command != "hold") refuse()
    return Futures.immediateVoidFuture()
  }

  companion object {
    const val GUIDE = "guide"
    const val OPEN = "Open Louise on the phone and tap “Guide me”."

    fun item(now: Car.Shown, map: ByteArray? = null): MediaItem = MediaItem.Builder().setMediaId(GUIDE).setMediaMetadata(
      MediaMetadata.Builder().setTitle(now.title.ifEmpty { "Guide me" }).setArtist(now.says.ifEmpty { "The places around you" })
        .setArtworkData(map, MediaMetadata.PICTURE_TYPE_FRONT_COVER).setIsPlayable(true).setIsBrowsable(false).setMediaType(MediaMetadata.MEDIA_TYPE_MUSIC).build()).build()

    private val COMMANDS = Player.Commands.Builder().addAll(
      Player.COMMAND_PLAY_PAUSE, Player.COMMAND_PREPARE, Player.COMMAND_STOP, Player.COMMAND_SEEK_TO_NEXT, Player.COMMAND_SEEK_TO_NEXT_MEDIA_ITEM,
      Player.COMMAND_SET_MEDIA_ITEM, Player.COMMAND_CHANGE_MEDIA_ITEMS, Player.COMMAND_GET_CURRENT_MEDIA_ITEM, Player.COMMAND_GET_TIMELINE,
      Player.COMMAND_GET_METADATA, Player.COMMAND_RELEASE).build()
  }
}

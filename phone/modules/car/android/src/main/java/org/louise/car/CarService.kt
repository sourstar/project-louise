package org.louise.car

import android.os.Bundle
import android.os.Looper
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.session.CommandButton
import androidx.media3.session.LibraryResult
import androidx.media3.session.MediaLibraryService
import androidx.media3.session.MediaSession
import androidx.media3.session.SessionCommand
import androidx.media3.session.SessionError
import androidx.media3.session.SessionResult
import com.google.common.collect.ImmutableList
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture

/** THE CAR'S SIDE (docs/notes/client-interfaces.md §9): a media app, by Media3's own service, which Android Auto
 *  finds and binds. It holds no guide: what is pressed goes to the app, which is open and follows the reader. */
class CarService : MediaLibraryService() {
  private var session: MediaLibrarySession? = null

  override fun onCreate() {
    super.onCreate()
    val player = GuidePlayer(Looper.getMainLooper())
    Car.player = player
    session = MediaLibrarySession.Builder(this, player, Library(packageName)).setMediaButtonPreferences(ImmutableList.of(MORE, SPEAK)).build()
  }

  override fun onGetSession(controllerInfo: MediaSession.ControllerInfo) = session

  /** No notification and no foreground service of its own: while the guide is on, the app has one, that of the
   *  positions; while it is off there is nothing to keep alive. */
  override fun onUpdateNotification(session: MediaSession, startInForegroundRequired: Boolean) = Unit

  override fun onDestroy() {
    Car.player = null
    session?.run { player.release(); release() }
    session = null
    super.onDestroy()
  }

  class Library(private val own: String) : MediaLibrarySession.Callback {
    /** WHO MAY CONNECT. The service is open to every app, and what it shows says where the reader is: the system's,
     *  Android Auto and this app, nobody else. */
    fun allowed(app: String, trusted: Boolean) = trusted || app == own || app in CARS

    override fun onConnect(session: MediaSession, controller: MediaSession.ControllerInfo): MediaSession.ConnectionResult =
      if (!allowed(controller.packageName, controller.isTrusted)) MediaSession.ConnectionResult.reject()
      else MediaSession.ConnectionResult.AcceptedResultBuilder(session)
        .setAvailableSessionCommands(MediaSession.ConnectionResult.DEFAULT_SESSION_AND_LIBRARY_COMMANDS.buildUpon().add(TELL_MORE).add(ASK).build())
        .setMediaButtonPreferences(ImmutableList.of(MORE, SPEAK)).build()

    override fun onCustomCommand(session: MediaSession, controller: MediaSession.ControllerInfo, customCommand: SessionCommand, args: Bundle):
      ListenableFuture<SessionResult> =
      Futures.immediateFuture(SessionResult(if (customCommand == TELL_MORE && Car.press("more") || customCommand == ASK && Car.hears && Car.press("speak")) SessionResult.RESULT_SUCCESS else SessionError.ERROR_INVALID_STATE))

    // -- the list: Android Auto takes only folders at the top, so the guide is in one
    override fun onGetLibraryRoot(session: MediaLibrarySession, browser: MediaSession.ControllerInfo, params: LibraryParams?):
      ListenableFuture<LibraryResult<MediaItem>> = Futures.immediateFuture(LibraryResult.ofItem(folder(ROOT), params))

    override fun onGetItem(session: MediaLibrarySession, browser: MediaSession.ControllerInfo, mediaId: String): ListenableFuture<LibraryResult<MediaItem>> =
      Futures.immediateFuture(when (mediaId) {
        ROOT, LOUISE -> LibraryResult.ofItem(folder(mediaId), null)
        GuidePlayer.GUIDE -> LibraryResult.ofItem(GuidePlayer.item(Car.Shown()), null)
        else -> LibraryResult.ofError(SessionError.ERROR_BAD_VALUE)
      })

    override fun onGetChildren(session: MediaLibrarySession, browser: MediaSession.ControllerInfo, parentId: String, page: Int, pageSize: Int,
                               params: LibraryParams?): ListenableFuture<LibraryResult<ImmutableList<MediaItem>>> =
      Futures.immediateFuture(when (parentId) {
        ROOT -> LibraryResult.ofItemList(listOf(folder(LOUISE)), params)
        LOUISE -> LibraryResult.ofItemList(listOf(GuidePlayer.item(Car.Shown())), params)
        else -> LibraryResult.ofError(SessionError.ERROR_BAD_VALUE)
      })

    /** "Play … on Louise": the words are a question; no words, or the item itself, are the guide. */
    override fun onAddMediaItems(mediaSession: MediaSession, controller: MediaSession.ControllerInfo, mediaItems: List<MediaItem>):
      ListenableFuture<List<MediaItem>> {
      asked(mediaItems)
      return Futures.immediateFuture(listOf(GuidePlayer.item(Car.shown)))
    }

    fun asked(items: List<MediaItem>) {
      val question = items.firstNotNullOfOrNull { it.requestMetadata.searchQuery?.trim()?.ifEmpty { null } } ?: return
      if (!Car.press("ask", question)) Car.player?.refuse()
    }

    private fun folder(id: String) = MediaItem.Builder().setMediaId(id).setMediaMetadata(
      MediaMetadata.Builder().setTitle("Louise").setIsBrowsable(true).setIsPlayable(false).setMediaType(MediaMetadata.MEDIA_TYPE_FOLDER_MIXED).build()).build()
  }

  companion object {
    const val ROOT = "root"
    const val LOUISE = "louise"
    val TELL_MORE = SessionCommand("org.louise.car.MORE", Bundle.EMPTY)
    val MORE: CommandButton = CommandButton.Builder(CommandButton.ICON_PLUS).setDisplayName("More of this").setSessionCommand(TELL_MORE).build()
    /** The phone's microphone, for one question: the car's own is the assistant's alone. */
    val ASK = SessionCommand("org.louise.car.SPEAK", Bundle.EMPTY)
    val SPEAK: CommandButton = CommandButton.Builder(CommandButton.ICON_UNDEFINED).setCustomIconResId(R.drawable.louise_ask).setDisplayName("Ask").setSessionCommand(ASK).build()
    /** Android Auto; its developers' stand-in for a car is the same app. */
    val CARS = setOf("com.google.android.projection.gearhead")
  }
}

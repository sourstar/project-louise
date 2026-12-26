package org.louise.car

import android.os.Bundle
import android.os.Looper
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.session.MediaSession
import androidx.media3.session.SessionError
import androidx.media3.session.SessionResult
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class CarTest {
  private val heard = mutableListOf<String>()
  private lateinit var player: GuidePlayer
  private fun settle() = shadowOf(Looper.getMainLooper()).idle()

  @Before fun open() {
    player = GuidePlayer(Looper.getMainLooper())
    Car.player = player
    Car.app = { command, question -> heard += listOf(command, question).filter { it.isNotEmpty() }.joinToString(" ") }
    Car.show(Car.Shown())
  }

  @After fun close() { Car.app = null; Car.player = null; Car.show(Car.Shown()); player.release() }

  @Test fun `with no guide on, play says what to do on the phone, until one is`() {
    assertFalse(player.playWhenReady)
    player.play(); settle()
    assertEquals(GuidePlayer.OPEN, player.playerError?.message)
    assertEquals(Player.STATE_IDLE, player.playbackState)
    assertEquals(emptyList<String>(), heard)
    Car.show(Car.Shown("telling", "Marienplatz", "90 m · ahead")); settle()
    assertNull(player.playerError)
    assertTrue(player.isPlaying)
    assertEquals("Marienplatz", player.mediaMetadata.title)
    assertEquals("90 m · ahead", player.mediaMetadata.artist)
  }

  @Test fun `the buttons steer the guide`() {
    Car.show(Car.Shown("telling", "Marienplatz", "")); settle()
    player.pause(); settle()
    Car.show(Car.Shown("held", "Marienplatz", "")); settle()
    assertFalse(player.playWhenReady)
    player.play(); settle()
    player.seekToNext(); settle()
    player.seekToNextMediaItem(); settle()
    assertEquals(listOf("hold", "go", "next", "next"), heard)
  }

  @Test fun `words said to the car are a question, none are the guide`() {
    val library = CarService.Library("org.louise.phone")
    fun say(q: String?) = library.asked(listOf(MediaItem.Builder().setMediaId("x")
      .setRequestMetadata(MediaItem.RequestMetadata.Builder().setSearchQuery(q).build()).build()))
    say("who built it"); settle()
    assertEquals(GuidePlayer.OPEN, player.playerError?.message)
    Car.show(Car.Shown("telling", "", "")); settle()
    say(" who built it "); say(""); say(null)
    assertEquals(listOf("ask who built it"), heard)
  }

  @Test fun `nobody but the car, the system and the app is told where the reader is`() {
    val library = CarService.Library("org.louise.phone")
    assertTrue(library.allowed("com.google.android.projection.gearhead", false))
    assertTrue(library.allowed("org.louise.phone", false))
    assertTrue(library.allowed("com.android.systemui", true))
    assertFalse(library.allowed("com.example.other", false))
  }

  @Test fun `a car finds the guide in the list, and presses more`() {
    val made = Robolectric.buildService(CarService::class.java).create()
    fun who(app: String) = MediaSession.ControllerInfo.createTestOnlyControllerInfo(app, 1, 1, 1, 1, false, Bundle.EMPTY, true)
    val car = who("com.google.android.projection.gearhead")
    val session = made.get().onGetSession(car)!!
    val library = CarService.Library("org.louise.phone")
    assertFalse(library.onConnect(session, who("com.example.other")).isAccepted)
    val met = library.onConnect(session, car)
    assertTrue(met.isAccepted && met.availableSessionCommands.contains(CarService.TELL_MORE))
    val root = library.onGetLibraryRoot(session, car, null).get().value!!
    val tabs = library.onGetChildren(session, car, root.mediaId, 0, 10, null).get().value!!
    assertEquals(listOf(true), tabs.map { it.mediaMetadata.isBrowsable })
    val inside = library.onGetChildren(session, car, tabs[0].mediaId, 0, 10, null).get().value!!
    assertEquals(listOf("Guide me" to true), inside.map { it.mediaMetadata.title to it.mediaMetadata.isPlayable })
    fun more() = library.onCustomCommand(session, car, CarService.TELL_MORE, Bundle.EMPTY).get().resultCode
    assertEquals(SessionError.ERROR_INVALID_STATE, more())
    Car.show(Car.Shown("telling", "Marienplatz", ""))
    assertEquals(SessionResult.RESULT_SUCCESS, more())
    assertEquals(listOf("more"), heard)
    made.destroy()
    assertNull(Car.player)
  }
}

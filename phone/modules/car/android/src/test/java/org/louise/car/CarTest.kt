package org.louise.car

import android.app.Notification
import android.content.Intent
import android.graphics.BitmapFactory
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
import org.robolectric.annotation.GraphicsMode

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
    fun ask() = library.onCustomCommand(session, car, CarService.ASK, Bundle.EMPTY).get().resultCode
    assertEquals("the phone would hear silence", SessionError.ERROR_INVALID_STATE, ask())
    Car.hears = true
    assertEquals(SessionResult.RESULT_SUCCESS, ask())
    assertEquals(listOf("more", "speak"), heard)
    Car.hears = false
    made.destroy()
    assertNull(Car.player)
  }

  @Test fun `the locked screen has one button, that asks while the guide is on`() {
    val made = Robolectric.buildService(EarService::class.java).create()
    fun send(action: String?) = made.get().onStartCommand(Intent(made.get(), EarService::class.java).setAction(action), 0, 1)
    send(EarService.ASK)
    assertTrue("left by an app that ended", shadowOf(made.get()).isStoppedBySelf)
    Car.show(Car.Shown("telling", "Marienplatz", "90 m"))
    send(null)
    assertTrue(Car.hears)
    val seen = shadowOf(made.get()).lastForegroundNotification
    assertEquals(Notification.VISIBILITY_PUBLIC, seen.visibility)
    assertEquals(listOf("Ask"), seen.actions.map { it.title })
    assertFalse("where the reader is, on a locked screen", seen.extras.toString().contains("Marienplatz"))
    assertEquals(EarService.ASK, shadowOf(seen.actions[0].actionIntent).savedIntent.action)
    send(EarService.ASK)
    assertEquals(listOf("speak"), heard)
    made.destroy()
    assertFalse(Car.hears)
  }

  @Test fun `the phone sleeps again, by itself at the latest`() {
    val app = org.robolectric.RuntimeEnvironment.getApplication()
    Awake.on(app)
    val lock = org.robolectric.shadows.ShadowPowerManager.getLatestWakeLock()
    assertTrue(lock.isHeld)
    Awake.off(app)
    assertFalse(lock.isHeld)
    Awake.on(app); shadowOf(Looper.getMainLooper()).idleFor(java.time.Duration.ofMillis(Awake.LONGEST + 1))
    assertFalse(org.robolectric.shadows.ShadowPowerManager.getLatestWakeLock().isHeld)
    Awake.off(app)
  }

  @Test @GraphicsMode(GraphicsMode.Mode.NATIVE) fun `the map is the picture of what is told, and goes with the guide`() {
    fun mark(x: Double, y: Double, name: String, kind: String) = """{"x":$x,"y":$y,"name":"$name","kind":"$kind"}"""
    val said = """{"radius_m":1000,"ahead":true,"north":310,"marks":[${listOf(mark(0.32, -0.6, "Frauenkirche", "now"), mark(-0.45, -0.3, "Theatinerkirche St. Kajetan und Adelheid", "new"),
      mark(0.5, 0.25, "Viktualienmarkt", "new"), mark(-0.95, 0.1, "Karolinenplatz", "new"), mark(0.36, -0.55, "Marienplatz", "new"), mark(-0.3, 0.62, "Asamkirche", "known"), mark(0.1, 0.05, "Altes Rathaus", "new")).joinToString(",")}],
      "ground":{"credit":"© OpenStreetMap","here":"Weinstraße","roads":[{"name":"Sonnenstraße","along":[-300,900,300,900]},{"name":"Landwehrstraße","along":[950,450,350,750]},
        {"name":"Zu lange Straße im Tal","along":[-800,-700,-700,-700]},{"name":"Unter der Frauenkirche","along":[-200,-500,700,-500]}],"main":[[-900,900,900,900]],"streets":[[0,-2000,0,2000]],"rivers":[],"water":[[[-600,400,-200,400,-200,800,-600,800,-600,400],[-500,500,-300,500,-300,700,-500,700,-500,500]]]}}"""
    // the maps LOUISE_MAP_IN names, to look at
    System.getenv("LOUISE_MAP_IN")?.split(",")?.forEach { java.io.File("$it.png").writeBytes(MapPicture.png(java.io.File(it).readText())) }
    val picture = MapPicture.png(said)
    System.getenv("LOUISE_MAP_OUT")?.let { java.io.File(it).writeBytes(picture) }
    assertEquals("Frauenkirche", MapPicture.names.first())
    assertTrue(MapPicture.names.size in 3..MapPicture.NAMES)
    assertEquals("Weinstraße", MapPicture.here)
    assertEquals("no room: too short, the reader's own street's name, and a place's", listOf("Landwehrstraße"), MapPicture.roads)
    assertTrue(picture.size < 300_000)
    val seen = BitmapFactory.decodeByteArray(picture, 0, picture.size)
    fun at(x: Int, y: Int) = seen.getPixel((360 + x * 0.3168f).toInt(), (360 + y * 0.3168f).toInt()) and 0xFFFFFF
    assertEquals("water", 0x16344A, at(-550, 450))
    assertEquals("an island", 0x0E141B, at(-400, 600))
    assertEquals("a street", 0x25313C, at(0, -850))
    assertEquals("a main street, in the circle alone", listOf(0x465867, 0x0E141B), listOf(at(-300, 900), at(-880, 900)))
    // where the reader goes: over the streets, and its end is written
    val led = MapPicture.png(said.replaceFirst("{", """{"way":[[0,0,0,-850,-600,-850],[-1100,0,-900,-400]],"goal":{"x":-0.6,"y":-0.85,"name":"Colmar"},"""))
    System.getenv("LOUISE_MAP_OUT")?.let { java.io.File("$it.way.png").writeBytes(led) }
    val shown = BitmapFactory.decodeByteArray(led, 0, led.size)
    fun over(x: Int, y: Int) = shown.getPixel((360 + x * 0.3168f).toInt(), (360 + y * 0.3168f).toInt()) and 0xFFFFFF
    assertEquals("the way over a street, not outside the circle", listOf(0x2F8F88, 0x0E141B), listOf(over(0, -850), over(-1030, -130)))
    assertTrue(MapPicture.names.toString(), "Colmar" in MapPicture.names)
    // each turn in the band over the map, at the same place
    val kinds = listOf("left", "slightly_right", "sharply_left", "keep_right", "back", "roundabout")
    val turns = kinds.map { MapPicture.png(said.replaceFirst("{", """{"turn":{"kind":"$it","exit":2,"name":"Straße des 17. Juni am Brandenburger Tor","far":"300 m"},""")) }
    System.getenv("LOUISE_MAP_OUT")?.let { o -> turns.forEachIndexed { i, p -> java.io.File("$o.turn$i.png").writeBytes(p) } }
    assertEquals("no two alike", kinds.size, turns.map { it.contentHashCode() }.toSet().size)
    turns.forEach { assertEquals(0x2F8F88, BitmapFactory.decodeByteArray(it, 0, it.size).getPixel(360, 100) and 0xFFFFFF) }
    Car.draw(picture); settle()
    assertNull("no guide, no map", player.mediaMetadata.artworkData)
    Car.show(Car.Shown("telling", "Frauenkirche", "")); Car.draw(picture); settle()
    assertTrue(picture.contentEquals(player.mediaMetadata.artworkData))
    Car.show(Car.Shown("held", "Frauenkirche", "")); settle()
    assertTrue(picture.contentEquals(player.mediaMetadata.artworkData))
    Car.show(Car.Shown()); settle()
    assertNull(player.mediaMetadata.artworkData)
    assertEquals(listOf("250 m", "1 km", "8 km"), listOf(250, 1000, 8000).map(MapPicture::distance))
  }

  @Test fun `a navigation app that speaks is told of, music is not, and one that never ends is let go`() {
    val app = org.robolectric.RuntimeEnvironment.getApplication()
    val sound = org.robolectric.shadow.api.Shadow.extract<org.robolectric.shadows.ShadowAudioManager>(app.getSystemService(android.media.AudioManager::class.java))
    fun of(usage: Int) = android.media.AudioAttributes.Builder().setUsage(usage).build()
    val music = of(android.media.AudioAttributes.USAGE_MEDIA)
    val way = of(android.media.AudioAttributes.USAGE_ASSISTANCE_NAVIGATION_GUIDANCE)
    val told = mutableListOf<Boolean>()
    fun plays(vararg a: android.media.AudioAttributes) { sound.setActivePlaybackConfigurationsFor(a.toList(), true); shadowOf(Looper.getMainLooper()).idle() }
    Guidance.listen(app) { told += it }
    plays(music); assertEquals(listOf<Boolean>(), told)
    plays(music, way); plays(way); plays(music); assertEquals(listOf(true, false), told)
    plays(way); shadowOf(Looper.getMainLooper()).idleFor(java.time.Duration.ofMillis(Guidance.LONGEST + 1))
    assertEquals(listOf(true, false, true, false), told)
    plays(music); assertEquals(4, told.size); plays(way); assertEquals(5, told.size)
    Guidance.end(); plays(music); assertEquals(5, told.size)
  }
}

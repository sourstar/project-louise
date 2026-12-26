package org.louise.car

import android.os.Handler
import android.os.Looper
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition

class CarModule : Module() {
  private val main = Handler(Looper.getMainLooper())

  override fun definition() = ModuleDefinition {
    Name("LouiseCar")
    Events("command", "guidance")
    OnCreate { main.post { Car.app = { command, question -> sendEvent("command", mapOf("command" to command, "question" to question)) }; appContext.reactContext?.let { Guidance.listen(it) { on -> sendEvent("guidance", mapOf("on" to on)) } } } }
    OnDestroy { main.post { Car.app = null; Guidance.end(); Car.show(Car.Shown()); appContext.reactContext?.let { EarService.close(it); Awake.off(it) } } }
    Function("show") { state: String, title: String, says: String -> main.post { Car.show(Car.Shown(state, title, says)) }; Unit }
    /** Whether a car is connected: a map is drawn for nobody else. */
    Function("connected") { Car.player != null }
    // drawn here, on the app's own thread, and shown on the main one
    Function("map") { drawing: String? -> val picture = drawing?.let(MapPicture::png); main.post { Car.draw(picture) }; Unit }
    /** Whether the microphone may be opened with the screen locked, from now on or no longer. */
    Function("ear") { open: Boolean -> main.post { appContext.reactContext?.let { if (open) EarService.open(it) else EarService.close(it) } }; Unit }
    Function("awake") { on: Boolean -> main.post { appContext.reactContext?.let { if (on) Awake.on(it) else Awake.off(it) } }; Unit }
    Function("tone") { name: String -> main.post { Awake.tone(name) }; Unit }
  }
}

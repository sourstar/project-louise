package org.louise.car

import android.os.Handler
import android.os.Looper
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition

class CarModule : Module() {
  private val main = Handler(Looper.getMainLooper())

  override fun definition() = ModuleDefinition {
    Name("LouiseCar")
    Events("command")
    OnCreate { main.post { Car.app = { command, question -> sendEvent("command", mapOf("command" to command, "question" to question)) } } }
    OnDestroy { main.post { Car.app = null; Car.show(Car.Shown()) } }
    Function("show") { state: String, title: String, says: String -> main.post { Car.show(Car.Shown(state, title, says)) }; Unit }
    /** Whether a car is connected: a map is drawn for nobody else. */
    Function("connected") { Car.player != null }
    // drawn here, on the app's own thread, and shown on the main one
    Function("map") { drawing: String? -> val picture = drawing?.let(MapPicture::png); main.post { Car.draw(picture) }; Unit }
  }
}

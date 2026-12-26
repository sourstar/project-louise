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
  }
}

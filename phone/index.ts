import { registerRootComponent } from 'expo';
import { AppRegistry } from 'react-native';
import { App } from './src/App.tsx';

registerRootComponent(App);
// what keeps the timers running with the screen locked: it does nothing, and is ended by Awake.kt
AppRegistry.registerHeadlessTask('ask', () => () => new Promise<void>(() => {}));

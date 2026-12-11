import { createApp } from 'vue'
import App from './App.vue'
import CompanionEntry from './components/CompanionEntry.vue'
import { isTauriDesktop } from './utils/transport'
import './styles.css'
import './companion.css'

createApp(isTauriDesktop() ? App : CompanionEntry).mount('#app')

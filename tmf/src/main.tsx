import { render } from 'preact'
import './styles.css'
import { App } from './ui/App'
import { restoreSession } from './store/state'

restoreSession()
render(<App />, document.getElementById('app')!)

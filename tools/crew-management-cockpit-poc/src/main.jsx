import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import SessionGate from './components/SessionGate'
import './App.css'

if (window.location.hostname === '127.0.0.1') {
  // Die Anmeldung gilt pro Rechnername, siehe Shell
  window.location.hostname = 'localhost'
} else {
  ReactDOM.createRoot(document.getElementById('root')).render(
    <React.StrictMode>
      <SessionGate>{(tenantId) => <App tenantId={tenantId} />}</SessionGate>
    </React.StrictMode>,
  )
}

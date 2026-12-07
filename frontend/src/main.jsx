import React from 'react'; import {createRoot} from 'react-dom/client'; import App from './App.jsx';
import SuperAdminApp from './superadmin/SuperAdminApp.jsx';
import './styles/compact-invoice.css';
import './styles/premium-theme.css';
import { currentPath } from './utils/routing.js'
import { API_ROOT } from './services/apiRoot.js'
import { installSecureTransport } from './services/secureTransport.js'
installSecureTransport({ apiRoot: API_ROOT, enabled: import.meta.env.VITE_API_ENCRYPTION !== 'off' })
const Root = currentPath().startsWith('/superadmin') ? SuperAdminApp : App;
createRoot(document.getElementById('root')).render(<React.StrictMode><Root/></React.StrictMode>)

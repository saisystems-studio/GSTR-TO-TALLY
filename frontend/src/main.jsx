import React from 'react'; import {createRoot} from 'react-dom/client'; import App from './App.jsx';
import SuperAdminApp from './superadmin/SuperAdminApp.jsx';
import './styles/compact-invoice.css';
import { currentPath } from './utils/routing.js'
const Root = currentPath().startsWith('/superadmin') ? SuperAdminApp : App;
createRoot(document.getElementById('root')).render(<React.StrictMode><Root/></React.StrictMode>)

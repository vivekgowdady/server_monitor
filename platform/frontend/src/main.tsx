import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import { AuthProvider } from "./lib/auth";
import "./styles/app.css";
import "./styles/auth.css";
import "./styles/servers.css";
import "./styles/server-detail.css";
import "./styles/server-legacy.css";
import "./styles/users.css";
import "./styles/settings.css";
import "./styles/dbmonitor.css";
import "./styles/dvr.css";
import "./styles/reports.css";
import "./styles/incidents.css";
import "./styles/appearance.css";
import { apply as applyAppearance } from "./lib/appearance";
import { registerServiceWorker } from "./lib/pwa";

applyAppearance();   // accent colour etc. (index.html already set the theme and layout attributes)
registerServiceWorker();

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <BrowserRouter>
      <AuthProvider>
        <App />
      </AuthProvider>
    </BrowserRouter>
  </React.StrictMode>,
);

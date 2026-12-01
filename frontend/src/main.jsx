import { ClerkProvider } from '@clerk/react';
import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App.jsx';
import './index.css';
import 'katex/dist/katex.min.css';

const RAW_KEY = (import.meta.env.VITE_CLERK_PUBLISHABLE_KEY || '').trim();
const HAS_CLERK = Boolean(RAW_KEY && !RAW_KEY.toLowerCase().includes('placeholder'));

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    {HAS_CLERK ? (
      <ClerkProvider publishableKey={RAW_KEY} afterSignOutUrl="/">
        <App hasClerk />
      </ClerkProvider>
    ) : (
      <App hasClerk={false} />
    )}
  </React.StrictMode>
);

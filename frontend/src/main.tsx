import '@fontsource-variable/hanken-grotesk';
import './styles.css';

import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { createClient } from './api';
import { Root } from './Root';

const client = createClient();

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <Root client={client} />
  </StrictMode>,
);

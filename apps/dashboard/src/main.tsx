import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';

import { Root, createQueryClient } from './App';
import './styles.css';

const container = document.getElementById('root');
if (container === null) {
  throw new Error('index.html has no #root element');
}

createRoot(container).render(
  <StrictMode>
    <Root queryClient={createQueryClient()} />
  </StrictMode>,
);

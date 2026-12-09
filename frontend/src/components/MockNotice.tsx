import { useId, useState } from 'react';
import { MOCK_SCENARIOS, type MockClient, type MockScenario } from '../api/mock/mockClient';

/**
 * Shown only while the mock adapter is in use, so that nobody mistakes
 * invented answers for real ones. Also picks which state the mock produces.
 */
export function MockNotice({ client, onChange }: { client: MockClient; onChange: () => void }) {
  const selectId = useId();
  const [scenario, setScenario] = useState<MockScenario>(client.getScenario());

  return (
    <div className="banner banner--mock" role="note">
      <div>
        <strong>Mock data.</strong> No backend is connected. Answers and sources on this page are invented.
      </div>
      <label className="banner__control" htmlFor={selectId}>
        Next answer
        <select
          id={selectId}
          value={scenario}
          onChange={(event) => {
            const next = event.target.value as MockScenario;
            client.setScenario(next);
            setScenario(next);
            onChange();
          }}
        >
          {Object.entries(MOCK_SCENARIOS).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      </label>
    </div>
  );
}

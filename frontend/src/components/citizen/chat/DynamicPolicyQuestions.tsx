import type { DynamicFieldDefinition } from "../../../api/citizen";

type Props = {
  fields: DynamicFieldDefinition[];
  answers: Record<string, unknown>;
  missingFields?: string[];
  onChange: (fieldId: string, value: unknown) => void;
  disabled?: boolean;
};

export default function DynamicPolicyQuestions({
  fields,
  answers,
  missingFields = [],
  onChange,
  disabled = false,
}: Props) {
  if (!fields.length) return null;

  return (
    <section className="policy-questions" aria-label="Additional information">
      <h3>Additional information</h3>
      <p>Please answer these questions to help process your grievance.</p>

      {fields.map((field) => {
        const value = answers[field.field_id];
        const missing = missingFields.includes(field.field_id);

        return (
          <div className="policy-question" key={field.field_id}>
            <label htmlFor={field.field_id}>
              {field.prompt}
              {field.required && <span aria-label="required"> *</span>}
            </label>

            {field.type === "text" && (
              <input
                id={field.field_id}
                type="text"
                value={String(value ?? "")}
                disabled={disabled}
                onChange={(event) =>
                  onChange(field.field_id, event.target.value)
                }
              />
            )}

            {field.type === "integer" && (
              <input
                id={field.field_id}
                type="number"
                min={field.minimum ?? undefined}
                max={field.maximum ?? undefined}
                value={value === undefined ? "" : String(value)}
                disabled={disabled}
                onChange={(event) =>
                  onChange(
                    field.field_id,
                    event.target.value === ""
                      ? ""
                      : Number(event.target.value),
                  )
                }
              />
            )}

            {field.type === "boolean" && (
              <select
                id={field.field_id}
                value={value === undefined ? "" : String(value)}
                disabled={disabled}
                onChange={(event) =>
                  onChange(
                    field.field_id,
                    event.target.value === ""
                      ? ""
                      : event.target.value === "true",
                  )
                }
              >
                <option value="">Select an answer</option>
                <option value="true">Yes</option>
                <option value="false">No</option>
              </select>
            )}

            {field.type === "enum" && (
              <select
                id={field.field_id}
                value={String(value ?? "")}
                disabled={disabled}
                onChange={(event) =>
                  onChange(field.field_id, event.target.value)
                }
              >
                <option value="">Select an option</option>
                {(field.options ?? []).map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            )}

            {missing && (
              <small role="alert">This field is required.</small>
            )}
          </div>
        );
      })}
    </section>
  );
}
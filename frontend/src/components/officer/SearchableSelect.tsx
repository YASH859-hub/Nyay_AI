import Select, { type StylesConfig } from "react-select";

type DropdownOption = {
  value: string;
  label: string;
};

const dropdownStyles: StylesConfig<DropdownOption, false> = {
  control: (base, state) => ({
    ...base,
    minHeight: "39px",
    height: "39px",
    borderRadius: "7px",
    borderColor: state.isFocused ? "#16877c" : "#d5deea",
    boxShadow: state.isFocused ? "0 0 0 3px rgba(0,106,99,.09)" : "none",
    backgroundColor: "#fff",
    cursor: "pointer",
    transition: "all .18s ease",
    "&:hover": {
      borderColor: "#9aafc4",
    },
  }),

  valueContainer: (base) => ({
    ...base,
    padding: "0 11px",
  }),

  singleValue: (base) => ({
    ...base,
    color: "#243b56",
    fontSize: "10px",
    fontWeight: 550,
  }),

  placeholder: (base) => ({
    ...base,
    color: "#8390a1",
    fontSize: "10px",
  }),

  indicatorsContainer: (base) => ({
    ...base,
    height: "37px",
  }),

  dropdownIndicator: (base, state) => ({
    ...base,
    padding: "0 9px",
    color: state.isFocused ? "#006a63" : "#687b91",
    transition: "transform .18s ease",
    transform: state.selectProps.menuIsOpen ? "rotate(180deg)" : "none",
    "&:hover": {
      color: "#006a63",
    },
  }),

  indicatorSeparator: () => ({
    display: "none",
  }),

  clearIndicator: (base) => ({
    ...base,
    padding: "0 4px",
    color: "#8390a1",
    "&:hover": {
      color: "#bd3930",
    },
  }),

  menu: (base) => ({
    ...base,
    marginTop: "6px",
    padding: "5px",
    border: "1px solid #e0e7ef",
    borderRadius: "8px",
    backgroundColor: "#fff",
    boxShadow: "0 12px 28px rgba(0,32,70,.13)",
    overflow: "hidden",
    zIndex: 100,
  }),

  menuList: (base) => ({
    ...base,
    padding: "3px",
    maxHeight: "240px",
  }),

  option: (base, state) => ({
    ...base,
    display: "flex",
    alignItems: "center",
    minHeight: "34px",
    marginBottom: "2px",
    padding: "8px 10px",
    borderRadius: "5px",
    backgroundColor: state.isSelected
      ? "#e6f3f1"
      : state.isFocused
        ? "#f1f6fb"
        : "#fff",
    color: state.isSelected ? "#006a63" : "#344b65",
    fontSize: "10px",
    fontWeight: state.isSelected ? 700 : 500,
    cursor: "pointer",
    transition: "background .12s ease",
    ":active": {
      backgroundColor: "#dcefeb",
    },
  }),

  noOptionsMessage: (base) => ({
    ...base,
    color: "#718096",
    fontSize: "10px",
  }),

  menuPortal: (base) => ({
    ...base,
    zIndex: 9999,
  }),
};

function SearchableSelect({
  label,
  placeholder,
  options,
  value,
  onChange,
}: {
  label: string;
  placeholder: string;
  options: DropdownOption[];
  value: string;
  onChange: (value: string) => void;
}) {
  const selectedOption = options.find((option) => option.value === value) ?? null;

  return (
    <label className="dq-select-wrap dq-react-select-wrap">
      <span>{label}</span>
      <Select<DropdownOption, false>
        options={options}
        value={selectedOption}
        onChange={(option) => onChange(option?.value ?? "")}
        placeholder={placeholder}
        styles={dropdownStyles}
        isClearable
        isSearchable
        isLoading={false}
        noOptionsMessage={() => "No matching options"}
        menuPortalTarget={document.body}
        menuPosition="fixed"
        menuPlacement="auto"
        classNamePrefix="dq-select"
      />
    </label>
  );
}

export default SearchableSelect;

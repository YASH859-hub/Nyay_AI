import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { getCategories, getCategory, getDepartments } from "./reference-api";

export function ReferenceDiscovery() {
  const [categoryId, setCategoryId] = useState("");
  const categories = useQuery({
    queryKey: ["reference", "categories", 1, 20],
    queryFn: () => getCategories(1, 20).then((response) => response.data),
  });
  const departments = useQuery({
    queryKey: ["reference", "departments", 1, 20],
    queryFn: () => getDepartments(1, 20).then((response) => response.data),
  });
  const category = useQuery({
    queryKey: ["reference", "category", categoryId],
    queryFn: () => getCategory(categoryId).then((response) => response.data),
    enabled: Boolean(categoryId),
  });

  if (categories.isLoading || departments.isLoading) return <p>Loading reference data...</p>;
  if (categories.isError || departments.isError) return <p>Reference data unavailable.</p>;
  if (!categories.data?.items.length) return <p>No categories found.</p>;

  return (
    <section>
      <label>
        Category
        <select value={categoryId} onChange={(event) => setCategoryId(event.target.value)}>
          <option value="">Select a category</option>
          {categories.data.items.map((item) => (
            <option key={item.category_id} value={item.category_id}>{item.category}</option>
          ))}
        </select>
      </label>
      {category.isLoading && <p>Loading category details...</p>}
      {category.data && <pre>{JSON.stringify(category.data, null, 2)}</pre>}
      <h2>Departments</h2>
      <ul>{departments.data?.items.map((item) => (
        <li key={item.department_id}>{item.department_name}</li>
      ))}</ul>
    </section>
  );
}
